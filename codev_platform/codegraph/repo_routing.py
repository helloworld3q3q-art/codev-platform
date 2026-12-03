"""使用现有 CodeGraph 索引证据路由多仓读请求。"""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3
from typing import Protocol, TypeVar
import unicodedata


class RepoBackend(Protocol):
    repo: Path


BackendT = TypeVar("BackendT", bound=RepoBackend)


@dataclass(frozen=True, slots=True)
class _RequestHints:
    symbols: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    allow_partial: bool = False


@dataclass(frozen=True, slots=True)
class _RepoEvidence:
    clue_scores: tuple[tuple[str, int], ...] = ()
    canonical_names: tuple[str, ...] = ()


_DIRECT_FIELDS: dict[str, tuple[str, ...]] = {
    "codegraph_search": ("query",),
    "codegraph_node": ("symbol",),
    "codegraph_callers": ("symbol",),
    "codegraph_callees": ("symbol",),
    "codegraph_impact": ("symbol",),
    "codegraph_trace": ("from", "to"),
}
_NATURAL_FIELDS: dict[str, str] = {
    "codegraph_context": "task",
    "codegraph_explore": "query",
}
_WORD = re.compile(r"[^\W\d]\w*", re.UNICODE)
_ASCII_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_QUOTED = re.compile(r"[`'\"]([^`'\"]+)[`'\"]")
_WRAPPING = "\"'`()[]{}<>,;:"


def route_repo_request(
    slots: list[tuple[str, BackendT]],
    tool: str,
    args: dict | None,
) -> tuple[list[tuple[str, BackendT]], dict]:
    """按本地索引证据缩小 fan-out，并在唯一时规范 Unicode 搜索词。

    该入口只做读侧优化。任一仓不可探测或规范名不唯一时保持调用方原始 slots/args，
    避免路由优化降低召回率。唯一例外是 ``codegraph_node``：没有精确索引证据时返回空
    槽位，由服务层给出符号/文件名的使用指引，避免无效符号触发全仓冷启动。
    """
    original = list(slots)
    forwarded = dict(args or {})
    hints = _request_hints(tool, forwarded)
    if not original or (not hints.symbols and not hints.paths):
        return original, forwarded

    evidence: list[_RepoEvidence] = []
    for _label, backend in original:
        observed = _probe_repo(getattr(backend, "repo", None), hints)
        if observed is None:
            return original, forwarded
        evidence.append(observed)

    selected_indices = _select_repo_indices(evidence)
    if not selected_indices and tool == "codegraph_node":
        return [], forwarded
    if not selected_indices:
        return original, forwarded
    selected = [slot for index, slot in enumerate(original) if index in selected_indices]

    query = forwarded.get("query")
    if tool == "codegraph_search" and _contains_non_ascii(query):
        names = {
            name
            for index, item in enumerate(evidence)
            if index in selected_indices
            for name in item.canonical_names
        }
        if len(names) == 1:
            forwarded["query"] = next(iter(names))
    return selected, forwarded


def _request_hints(tool: str, args: dict) -> _RequestHints:
    if tool in _DIRECT_FIELDS:
        values = [args.get(field) for field in _DIRECT_FIELDS[tool]]
        symbols = _dedup(symbol for value in values for symbol in _symbol_hints(value))
        paths = _dedup(path for value in values for path in _path_hints(value))
        return _RequestHints(
            symbols=symbols,
            paths=paths,
            allow_partial=tool == "codegraph_search",
        )

    field = _NATURAL_FIELDS.get(tool)
    if field is None:
        return _RequestHints()
    value = args.get(field)
    symbols = list(_distinctive_ascii_hints(value))
    for quoted in _QUOTED.findall(str(value or "")):
        symbols.extend(_symbol_hints(quoted))
    return _RequestHints(
        symbols=_dedup(symbols),
        paths=_dedup(_path_hints(value)),
    )


def _symbol_hints(value: object) -> tuple[str, ...]:
    text = _normalize_text(value)
    if not text:
        return ()
    symbols: list[str] = []
    for token in _WORD.findall(text):
        symbols.append(token)
    for token in re.split(r"\s+", text):
        token = token.strip(_WRAPPING)
        if "." in token and "/" not in token and "\\" not in token:
            symbols.append(token)
    return _dedup(symbols)


def _distinctive_ascii_hints(value: object) -> tuple[str, ...]:
    out = []
    for token in _ASCII_IDENTIFIER.findall(_normalize_text(value)):
        if "_" in token or "$" in token or any(char.isupper() for char in token[1:]):
            out.append(token)
    return _dedup(out)


def _path_hints(value: object) -> tuple[str, ...]:
    paths = []
    for raw in _normalize_text(value).split():
        token = raw.strip(_WRAPPING).replace("\\", "/").strip("/")
        if "/" in token and "." in token.rsplit("/", 1)[-1]:
            paths.append(token)
    return _dedup(paths)


def _probe_repo(repo: object, hints: _RequestHints) -> _RepoEvidence | None:
    if not isinstance(repo, Path):
        return None
    db = repo / ".codegraph" / "codegraph.db"
    if not db.is_file():
        return None
    try:
        conn = _open_probe_connection(db)
        try:
            columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(nodes)")}
            if not {"name", "file_path"}.issubset(columns):
                return None
            has_nodes_fts = (
                conn.execute(
                    "SELECT 1 FROM sqlite_master "
                    "WHERE type = 'table' AND name = 'nodes_fts' LIMIT 1"
                ).fetchone()
                is not None
            )
            clue_scores: list[tuple[str, int]] = []
            names: set[str] = set()
            for path in hints.paths:
                path_score = _path_score(conn, path)
                if path_score > 0:
                    clue_scores.append((_clue_key("path", path), path_score))
            for symbol in hints.symbols:
                symbol_score, matches = _symbol_score(
                    conn,
                    symbol,
                    has_qualified_name="qualified_name" in columns,
                    has_nodes_fts=has_nodes_fts,
                    allow_partial=hints.allow_partial,
                )
                if symbol_score > 0:
                    clue_scores.append((_clue_key("symbol", symbol), symbol_score))
                names.update(matches)
            return _RepoEvidence(
                clue_scores=tuple(clue_scores),
                canonical_names=tuple(sorted(names)),
            )
        finally:
            conn.close()
    except (OSError, sqlite3.Error, TypeError, ValueError):
        return None


def _open_probe_connection(db: Path) -> sqlite3.Connection:
    """以不产生副作用的方式打开路由证据库。

    WSL 挂载盘上的 SQLite 可能在常规 ``mode=ro`` 连接后的首次读取 shared-memory
    文件时返回 ``SQLITE_CANTOPEN``。此处仅在没有可能承载未 checkpoint 提交的 sidecar
    时，使用 immutable 快照读取主库；若存在 WAL 或 rollback journal，宁可让调用方
    退回全仓 fan-out，也不忽略增量数据。
    """
    uri = db.resolve().as_uri()
    try:
        return _open_readable_probe_connection(uri, immutable=False)
    except (OSError, sqlite3.Error):
        if _has_uncheckpointed_sidecar(db):
            raise
        return _open_readable_probe_connection(uri, immutable=True)


def _open_readable_probe_connection(uri: str, *, immutable: bool) -> sqlite3.Connection:
    conn = _connect_probe_uri(uri, immutable=immutable)
    try:
        conn.execute("PRAGMA schema_version").fetchone()
    except (OSError, sqlite3.Error):
        with suppress(OSError, sqlite3.Error):
            conn.close()
        raise
    return conn


def _connect_probe_uri(uri: str, *, immutable: bool) -> sqlite3.Connection:
    suffix = "?mode=ro&immutable=1" if immutable else "?mode=ro"
    return sqlite3.connect(f"{uri}{suffix}", uri=True)


def _has_uncheckpointed_sidecar(db: Path) -> bool:
    return any(db.with_name(f"{db.name}{suffix}").exists() for suffix in ("-wal", "-journal"))


def _select_repo_indices(evidence: list[_RepoEvidence]) -> set[int]:
    """保留每条最稀缺强证据的仓，兼顾降噪与真实跨仓链路。"""
    by_repo = [dict(item.clue_scores) for item in evidence]
    best_by_clue: dict[str, int] = {}
    for scores in by_repo:
        for clue, score in scores.items():
            best_by_clue[clue] = max(score, best_by_clue.get(clue, 0))
    if not best_by_clue:
        return set()

    contenders = {
        clue: {index for index, scores in enumerate(by_repo) if scores.get(clue) == best_score}
        for clue, best_score in best_by_clue.items()
    }
    min_repo_count = min(len(indices) for indices in contenders.values() if indices)
    return {
        index
        for indices in contenders.values()
        if len(indices) == min_repo_count
        for index in indices
    }


def _clue_key(kind: str, value: str) -> str:
    return f"{kind}:{_normalize_text(value).casefold()}"


def _path_score(conn: sqlite3.Connection, path: str) -> int:
    normalized = path.replace("\\", "/").strip("/")
    escaped = _escape_like(normalized)
    row = conn.execute(
        "SELECT 1 FROM nodes WHERE file_path = ? OR file_path LIKE ? ESCAPE '\\' LIMIT 1",
        (normalized, f"%/{escaped}"),
    ).fetchone()
    return 120 if row is not None else 0


def _symbol_score(
    conn: sqlite3.Connection,
    symbol: str,
    *,
    has_qualified_name: bool,
    has_nodes_fts: bool,
    allow_partial: bool,
) -> tuple[int, tuple[str, ...]]:
    normalized = symbol.strip(_WRAPPING)
    if not normalized:
        return 0, ()
    qualified_sql = " OR qualified_name = ?" if has_qualified_name else ""
    params: list[str | int] = [normalized]
    if has_qualified_name:
        params.append(normalized)
    params.append(12)
    rows = conn.execute(
        f"SELECT DISTINCT name FROM nodes WHERE name = ?{qualified_sql} LIMIT ?",
        params,
    ).fetchall()
    if rows:
        return 100, tuple(str(row[0]) for row in rows if row[0])
    if not allow_partial:
        return 0, ()
    if has_nodes_fts:
        phrase = normalized.replace('"', '""')
        rows = conn.execute(
            "SELECT DISTINCT n.name FROM nodes_fts AS f "
            "JOIN nodes AS n ON n.rowid = f.rowid "
            "WHERE nodes_fts MATCH ? LIMIT 12",
            (f'name : "{phrase}"*',),
        ).fetchall()
    else:
        escaped = _escape_like(normalized)
        rows = conn.execute(
            "SELECT DISTINCT name FROM nodes WHERE name LIKE ? ESCAPE '\\' LIMIT 12",
            (f"{escaped}%",),
        ).fetchall()
    names = tuple(str(row[0]) for row in rows if row[0])
    if not names:
        return 0, ()
    return 80, names


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _normalize_text(value: object) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip()


def _contains_non_ascii(value: object) -> bool:
    return any(ord(char) > 127 for char in str(value or ""))


def _dedup(values) -> tuple[str, ...]:
    return tuple(dict.fromkeys(value for value in values if value))


__all__ = ["route_repo_request"]
