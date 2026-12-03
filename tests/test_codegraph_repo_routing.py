from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sqlite3

from codev_platform.codegraph import repo_routing


class _DeferredReadFailure:
    def __init__(self) -> None:
        self.closed = False

    def execute(self, statement: str):
        assert statement == "PRAGMA schema_version"
        raise sqlite3.OperationalError("unable to open database file")

    def close(self) -> None:
        self.closed = True


def _indexed_repo(tmp_path: Path, name: str, *symbols: str) -> Path:
    repo = tmp_path / name
    db_dir = repo / ".codegraph"
    db_dir.mkdir(parents=True)
    db = db_dir / "codegraph.db"
    conn = sqlite3.connect(db)
    try:
        conn.execute(
            "CREATE TABLE nodes (name TEXT NOT NULL, file_path TEXT NOT NULL, qualified_name TEXT)"
        )
        for symbol in symbols:
            conn.execute(
                "INSERT INTO nodes (name, file_path, qualified_name) VALUES (?, ?, ?)",
                (symbol, f"src/{symbol}.java", symbol),
            )
        conn.commit()
    finally:
        conn.close()
    return repo


def _slots(*repos: Path) -> list[tuple[str, SimpleNamespace]]:
    return [(repo.name, SimpleNamespace(repo=repo)) for repo in repos]


def test_首次只读探测失败且无wal时以immutable证据收敛到目标仓(monkeypatch, tmp_path: Path):
    target = _indexed_repo(tmp_path, "target", "DemoOrderCargoDTO")
    other = _indexed_repo(tmp_path, "other")
    target_db = target / ".codegraph" / "codegraph.db"
    other_db = other / ".codegraph" / "codegraph.db"
    target_uri = target_db.resolve().as_uri()
    other_uri = other_db.resolve().as_uri()
    original_connect = sqlite3.connect
    observed: list[tuple[str, bool]] = []
    failed_connection = _DeferredReadFailure()

    def connect(uri: str, *, immutable: bool):
        observed.append((uri, immutable))
        if uri == target_uri and not immutable:
            return failed_connection
        return original_connect({target_uri: target_db, other_uri: other_db}[uri])

    monkeypatch.setattr(repo_routing, "_connect_probe_uri", connect)

    selected, forwarded = repo_routing.route_repo_request(
        _slots(target, other),
        "codegraph_search",
        {"query": "DemoOrderCargoDTO", "kind": "class", "limit": 5},
    )

    assert [label for label, _backend in selected] == ["target"]
    assert forwarded == {"query": "DemoOrderCargoDTO", "kind": "class", "limit": 5}
    assert failed_connection.closed
    assert observed[:2] == [(target_uri, False), (target_uri, True)]


def test_首次只读探测失败但存在wal时保持全仓回退(monkeypatch, tmp_path: Path):
    target = _indexed_repo(tmp_path, "target", "DemoOrderCargoDTO")
    other = _indexed_repo(tmp_path, "other")
    target_db = target / ".codegraph" / "codegraph.db"
    (target_db.parent / f"{target_db.name}-wal").touch()
    target_uri = target_db.resolve().as_uri()
    observed: list[tuple[str, bool]] = []
    failed_connection = _DeferredReadFailure()

    def connect(uri: str, *, immutable: bool):
        observed.append((uri, immutable))
        if uri == target_uri and not immutable:
            return failed_connection
        raise AssertionError("存在 WAL 时不应尝试 immutable 连接")

    monkeypatch.setattr(repo_routing, "_connect_probe_uri", connect)

    slots = _slots(target, other)
    selected, forwarded = repo_routing.route_repo_request(
        slots,
        "codegraph_search",
        {"query": "DemoOrderCargoDTO", "kind": "class", "limit": 5},
    )

    assert selected == slots
    assert forwarded == {"query": "DemoOrderCargoDTO", "kind": "class", "limit": 5}
    assert failed_connection.closed
    assert observed == [(target_uri, False)]
