"""CodeGraph trace 的平台侧同名符号门禁。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3


_QUALIFIED_SYMBOL = re.compile(r"[./\\]|::")
_PATH_QUALIFIED_SYMBOL = re.compile(r"[/\\]")
_OWNER_QUALIFIED_SYMBOL = re.compile(
    r"^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+$"
)
_HTTP_ROUTE_SYMBOL = re.compile(
    r"^(?:GET|POST|PUT|PATCH|DELETE|OPTIONS|HEAD|TRACE)\s+/|^/",
    re.IGNORECASE,
)
_TRACE_NODE_KINDS = (
    "class",
    "component",
    "function",
    "interface",
    "method",
    "route",
    "type",
)
_TRACE_OWNER_KINDS = ("class", "component", "interface", "type")
_CANDIDATE_LIMIT = 8


@dataclass(frozen=True, slots=True)
class TraceCandidate:
    kind: str
    file: str
    line: int | None
    qualifier: str


@dataclass(frozen=True, slots=True)
class TraceAmbiguity:
    field: str
    symbol: str
    count: int
    candidates: tuple[TraceCandidate, ...]


@dataclass(frozen=True, slots=True)
class TraceNodeRef:
    id: str
    kind: str
    name: str
    file: str
    line: int | None
    end_line: int | None
    signature: str | None


@dataclass(frozen=True, slots=True)
class ExactTraceSelection:
    source: TraceNodeRef
    target: TraceNodeRef


class TraceResolutionError(ValueError):
    """路径限定符不能安全解析为唯一 CodeGraph 节点。"""


def _is_qualified(symbol: str) -> bool:
    return _QUALIFIED_SYMBOL.search(symbol) is not None


def _path_qualifier(file_path: str, symbol: str) -> str:
    """生成 CodeGraph 可识别、且不含绝对仓路径的文件限定符。"""
    parts = [part for part in file_path.replace("\\", "/").split("/") if part]
    if not parts:
        return symbol
    parts[-1] = parts[-1].rsplit(".", 1)[0]
    return "/".join([*parts[-3:], symbol])


def find_trace_ambiguities(repo: Path, args: dict | None) -> list[TraceAmbiguity]:
    """检查 trace 的裸 ``from``/``to`` 是否对应多个可遍历符号。

    索引缺失或 SQLite 暂不可读时 fail-open，交给上游 CodeGraph 返回自己的诊断。
    """
    db = repo / ".codegraph" / "codegraph.db"
    if not db.is_file():
        return []
    values = dict(args or {})
    fields = [
        (field, value.strip())
        for field in ("from", "to")
        if isinstance((value := values.get(field)), str)
        and value.strip()
        and not _is_qualified(value.strip())
    ]
    if not fields:
        return []

    placeholders = ",".join("?" for _ in _TRACE_NODE_KINDS)
    sql = (
        "SELECT kind, file_path, start_line FROM nodes "
        f"WHERE name = ? AND kind IN ({placeholders}) "
        "ORDER BY file_path, start_line, id"
    )
    try:
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
        try:
            ambiguities: list[TraceAmbiguity] = []
            for field, symbol in fields:
                rows = conn.execute(sql, (symbol, *_TRACE_NODE_KINDS)).fetchall()
                if len(rows) <= 1:
                    continue
                candidates = tuple(
                    TraceCandidate(
                        kind=str(row[0]),
                        file=str(row[1] or ""),
                        line=int(row[2]) if row[2] is not None else None,
                        qualifier=_path_qualifier(str(row[1] or ""), symbol),
                    )
                    for row in rows[:_CANDIDATE_LIMIT]
                )
                ambiguities.append(
                    TraceAmbiguity(
                        field=field,
                        symbol=symbol,
                        count=len(rows),
                        candidates=candidates,
                    )
                )
            return ambiguities
        finally:
            conn.close()
    except (OSError, sqlite3.Error):
        return []


def format_trace_ambiguities(ambiguities: list[TraceAmbiguity]) -> str:
    """生成可直接回给 MCP 客户端的稳定消歧说明。"""
    lines = [
        "codegraph_trace 存在同名符号歧义，已拒绝静默选择；请使用候选限定符重试。"
    ]
    for ambiguity in ambiguities:
        lines.append(f"{ambiguity.field}={ambiguity.symbol!r} 命中 {ambiguity.count} 个符号：")
        for candidate in ambiguity.candidates:
            location = candidate.file
            if candidate.line is not None:
                location = f"{location}:{candidate.line}"
            lines.append(
                f"- {candidate.kind} {location}；限定符 {candidate.qualifier!r}"
            )
        hidden = ambiguity.count - len(ambiguity.candidates)
        if hidden > 0:
            lines.append(f"- 另有 {hidden} 个候选未展开")
    return "\n".join(lines)


def resolve_exact_trace(repo: Path, args: dict | None) -> ExactTraceSelection | None:
    """把含路径限定符的 trace 两端解析为唯一节点 ID。

    上游 CodeGraph 的限定符仍先经过 FTS top-N，目标同名符号较多时可能在过滤前被截掉。
    平台直接只读 SQLite 按文件后缀解析；纯裸符号或语义限定符继续交给上游实现。
    """
    values = dict(args or {})
    source = _trace_symbol(values.get("from"))
    target = _trace_symbol(values.get("to"))
    if source is None or target is None:
        return None
    if not (
        _is_path_qualified(source)
        or _is_path_qualified(target)
        or _is_owner_qualified(source)
        or _is_owner_qualified(target)
    ):
        return None

    db = repo / ".codegraph" / "codegraph.db"
    if not db.is_file():
        return None
    try:
        conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
        try:
            return ExactTraceSelection(
                source=_resolve_trace_node(conn, "from", source),
                target=_resolve_trace_node(conn, "to", target),
            )
        finally:
            conn.close()
    except TraceResolutionError:
        raise
    except (OSError, sqlite3.Error):
        return None


def _trace_symbol(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _is_path_qualified(symbol: str) -> bool:
    return (
        _PATH_QUALIFIED_SYMBOL.search(symbol) is not None
        and _HTTP_ROUTE_SYMBOL.search(symbol) is None
        and "://" not in symbol
    )


def _is_owner_qualified(symbol: str) -> bool:
    return (
        _OWNER_QUALIFIED_SYMBOL.fullmatch(symbol) is not None
        and _HTTP_ROUTE_SYMBOL.search(symbol) is None
        and "://" not in symbol
    )


def _resolve_trace_node(conn, field: str, symbol: str) -> TraceNodeRef:
    name, path_hint = _split_path_qualifier(symbol)
    owner_hint = None
    if path_hint is None and _is_owner_qualified(symbol):
        owner_hint, name = symbol.rsplit(".", 1)
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(nodes)")}
    end_line = "end_line" if "end_line" in columns else "start_line"
    signature = "signature" if "signature" in columns else "NULL"
    placeholders = ",".join("?" for _ in _TRACE_NODE_KINDS)
    rows = conn.execute(
        "SELECT id, kind, name, file_path, start_line, "
        f"{end_line}, {signature} FROM nodes "
        f"WHERE name = ? AND kind IN ({placeholders}) "
        "ORDER BY file_path, start_line, id",
        (name, *_TRACE_NODE_KINDS),
    ).fetchall()
    if path_hint is not None:
        rows = [row for row in rows if _file_matches_hint(str(row[3] or ""), path_hint)]
    elif owner_hint is not None:
        rows = _members_of_owner(conn, rows, owner_hint)
    if len(rows) != 1:
        reason = "未找到" if not rows else f"命中 {len(rows)} 个"
        raise TraceResolutionError(
            f"codegraph_trace 的 {field} 限定符 {symbol!r} {reason}符号；"
            "请使用错误候选中给出的文件限定符。"
        )
    row = rows[0]
    return TraceNodeRef(
        id=str(row[0]),
        kind=str(row[1]),
        name=str(row[2]),
        file=str(row[3] or ""),
        line=int(row[4]) if row[4] is not None else None,
        end_line=int(row[5]) if row[5] is not None else None,
        signature=str(row[6]) if row[6] is not None else None,
    )


def _members_of_owner(conn, rows: list[tuple], owner_hint: str) -> list[tuple]:
    """用 ``contains`` 关系筛选 owner 的成员；不按文件名猜归属。"""
    if not rows:
        return []
    member_ids = [str(row[0]) for row in rows]
    member_placeholders = ",".join("?" for _ in member_ids)
    owner_placeholders = ",".join("?" for _ in _TRACE_OWNER_KINDS)
    owners_by_member: dict[str, list[tuple[str, str]]] = {}
    for member_id, owner_name, owner_file in conn.execute(
        "SELECT edge.target, owner.name, owner.file_path FROM edges AS edge "
        "JOIN nodes AS owner ON owner.id = edge.source "
        f"WHERE edge.kind = 'contains' AND edge.target IN ({member_placeholders}) "
        f"AND owner.kind IN ({owner_placeholders})",
        (*member_ids, *_TRACE_OWNER_KINDS),
    ):
        owners_by_member.setdefault(str(member_id), []).append(
            (str(owner_name or ""), str(owner_file or ""))
        )
    return [
        row
        for row in rows
        if any(
            _owner_matches_hint(owner_name, owner_file, owner_hint)
            for owner_name, owner_file in owners_by_member.get(str(row[0]), ())
        )
    ]


def _owner_matches_hint(owner_name: str, owner_file: str, owner_hint: str) -> bool:
    simple_name = owner_hint.rsplit(".", 1)[-1]
    if owner_name not in {owner_hint, simple_name}:
        return False
    if "." not in owner_hint or owner_name == owner_hint:
        return True
    path_hint = owner_hint.replace(".", "/")
    normalized = owner_file.replace("\\", "/").strip("/")
    if not normalized:
        return False
    stem_path = normalized.rsplit(".", 1)[0]
    return stem_path == path_hint or stem_path.endswith(f"/{path_hint}")


def _split_path_qualifier(symbol: str) -> tuple[str, str | None]:
    normalized = symbol.replace("\\", "/").strip("/")
    if "/" not in normalized:
        return symbol, None
    parts = [part for part in normalized.split("/") if part]
    if len(parts) < 2 or any(part == ".." for part in parts):
        raise TraceResolutionError(f"codegraph_trace 路径限定符 {symbol!r} 无效。")
    return parts[-1], "/".join(parts[:-1])


def _file_matches_hint(file_path: str, path_hint: str) -> bool:
    normalized = file_path.replace("\\", "/").strip("/")
    if not normalized:
        return False
    parts = normalized.split("/")
    parts[-1] = parts[-1].rsplit(".", 1)[0]
    stem_path = "/".join(parts)
    return stem_path == path_hint or stem_path.endswith(f"/{path_hint}")


__all__ = [
    "ExactTraceSelection",
    "TraceAmbiguity",
    "TraceCandidate",
    "TraceNodeRef",
    "TraceResolutionError",
    "find_trace_ambiguities",
    "format_trace_ambiguities",
    "resolve_exact_trace",
]
