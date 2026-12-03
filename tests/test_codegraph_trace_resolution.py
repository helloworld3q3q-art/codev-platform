from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from codev_platform.codegraph.exact_trace import render_exact_trace
from codev_platform.codegraph.trace_adjacency import TraceAdjacency
from codev_platform.codegraph.trace_resolution import (
    TraceResolutionError,
    find_trace_ambiguities,
    format_trace_ambiguities,
    resolve_exact_trace,
)


def _seed(repo: Path) -> None:
    db = repo / ".codegraph" / "codegraph.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE nodes ("
        "id TEXT, kind TEXT, name TEXT, file_path TEXT, start_line INTEGER, "
        "end_line INTEGER, signature TEXT)"
    )
    conn.executemany(
        "INSERT INTO nodes VALUES (?,?,?,?,?,?,?)",
        [
            ("f1", "function", "handleQuery", "src/views/orders/list/index.vue", 2, 4, "()"),
            ("f2", "function", "handleQuery", "src/views/users/list/index.vue", 2, 4, "()"),
            ("f3", "function", "queryOrders", "src/api/orders.ts", 1, 3, "()"),
            ("i1", "import", "handleQuery", "src/entry.ts", 1, 1, None),
        ],
    )
    conn.execute(
        "CREATE TABLE edges (id INTEGER PRIMARY KEY, source TEXT, target TEXT, kind TEXT)"
    )
    conn.execute("INSERT INTO edges VALUES (1, 'f1', 'f3', 'calls')")
    conn.commit()
    conn.close()

    sources = {
        "src/views/orders/list/index.vue": "<script setup>\nfunction handleQuery() {\n  return queryOrders()\n}\n",
        "src/views/users/list/index.vue": "<script setup>\nfunction handleQuery() {\n  return queryUsers()\n}\n",
        "src/api/orders.ts": "export function queryOrders() {\n  return request('/orders')\n}\n",
    }
    for relative, content in sources.items():
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def test_bare_trace_symbol_returns_actionable_candidates(tmp_path):
    _seed(tmp_path)

    result = find_trace_ambiguities(
        tmp_path,
        {"from": "handleQuery", "to": "queryOrders"},
    )

    assert len(result) == 1
    assert result[0].field == "from"
    assert result[0].count == 2
    assert {candidate.qualifier for candidate in result[0].candidates} == {
        "orders/list/index/handleQuery",
        "users/list/index/handleQuery",
    }
    message = format_trace_ambiguities(result)
    assert "拒绝静默选择" in message
    assert "src/views/orders/list/index.vue:2" in message


def test_qualified_trace_symbol_bypasses_ambiguity_guard(tmp_path):
    _seed(tmp_path)

    result = find_trace_ambiguities(
        tmp_path,
        {"from": "orders/list/index/handleQuery", "to": "queryOrders"},
    )

    assert result == []


def test_qualified_trace_resolves_exact_node_and_renders_path(tmp_path):
    _seed(tmp_path)

    selection = resolve_exact_trace(
        tmp_path,
        {"from": "orders/list/index/handleQuery", "to": "queryOrders"},
    )

    assert selection is not None
    assert selection.source.id == "f1"
    assert selection.target.id == "f3"
    rendered = render_exact_trace(tmp_path, selection)
    assert "Exact Call Path (2 symbols)" in rendered
    assert "src/views/orders/list/index.vue:2" in rendered
    assert "src/api/orders.ts:1" in rendered
    assert "return queryOrders()" in rendered


def test_trace_adjacency_queries_only_requested_frontier_and_caches_it(tmp_path):
    _seed(tmp_path)
    db = tmp_path / ".codegraph" / "codegraph.db"
    conn = sqlite3.connect(db)
    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        adjacency = TraceAdjacency(conn)
        assert adjacency.neighbors("f1") == ("f3",)
        first_query_count = len(statements)
        assert adjacency.neighbors("f1") == ("f3",)
    finally:
        conn.close()

    edge_reads = [sql.upper() for sql in statements if "FROM EDGES" in sql.upper()]
    assert any("SOURCE IN (" in sql and "KIND = 'CALLS'" in sql for sql in edge_reads)
    assert not any("WHERE KIND = 'CALLS'" in sql for sql in edge_reads)
    assert len(statements) == first_query_count


def test_unknown_path_qualifier_fails_closed(tmp_path):
    _seed(tmp_path)

    with pytest.raises(TraceResolutionError, match="未找到"):
        resolve_exact_trace(
            tmp_path,
            {"from": "missing/list/index/handleQuery", "to": "queryOrders"},
        )


def test_http_route_is_not_treated_as_file_qualifier(tmp_path):
    _seed(tmp_path)

    assert resolve_exact_trace(
        tmp_path,
        {"from": "POST /orders/query", "to": "queryOrders"},
    ) is None


def test_exact_trace_follows_interface_dispatch(tmp_path):
    db = tmp_path / ".codegraph" / "codegraph.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE nodes (id TEXT, kind TEXT, name TEXT, file_path TEXT, "
        "start_line INTEGER, end_line INTEGER, signature TEXT)"
    )
    signature = "Page<Row> (QueryDTO queryDto)"
    conn.executemany(
        "INSERT INTO nodes VALUES (?,?,?,?,?,?,?)",
        [
            ("controller_type", "class", "OrderController", "src/web/OrderController.java", 1, 1, None),
            ("controller", "method", "queryPage", "src/web/OrderController.java", 1, 1, signature),
            ("iface", "interface", "OrderQueryService", "src/service/OrderQueryService.java", 1, 1, None),
            ("iface_method", "method", "queryPage", "src/service/OrderQueryService.java", 2, 2, signature),
            ("impl", "class", "OrderQueryServiceImpl", "src/service/OrderQueryServiceImpl.java", 1, 1, None),
            ("impl_method", "method", "queryPage", "src/service/OrderQueryServiceImpl.java", 2, 2, signature),
        ],
    )
    conn.execute(
        "CREATE TABLE edges (id INTEGER PRIMARY KEY, source TEXT, target TEXT, kind TEXT)"
    )
    conn.executemany(
        "INSERT INTO edges(source,target,kind) VALUES (?,?,?)",
        [
            ("controller_type", "controller", "contains"),
            ("controller", "iface_method", "calls"),
            ("impl", "iface", "implements"),
            ("iface", "iface_method", "contains"),
            ("impl", "impl_method", "contains"),
        ],
    )
    conn.commit()
    conn.close()
    for relative in ("src/web/OrderController.java", "src/service/OrderQueryServiceImpl.java"):
        source = tmp_path / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("class LineOne {}\nPage<Row> queryPage() {}\n", encoding="utf-8")

    selection = resolve_exact_trace(
        tmp_path,
        {
            "from": "OrderController.queryPage",
            "to": "OrderQueryServiceImpl.queryPage",
        },
    )

    assert selection is not None
    rendered = render_exact_trace(tmp_path, selection)
    assert "Exact Call Path (3 symbols)" in rendered
    assert "interface dispatch (implements + contains)" in rendered


def test_owner_qualified_trace_fails_closed_for_overloaded_member(tmp_path):
    db = tmp_path / ".codegraph" / "codegraph.db"
    db.parent.mkdir(parents=True)
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE nodes (id TEXT, kind TEXT, name TEXT, file_path TEXT, "
        "start_line INTEGER, end_line INTEGER, signature TEXT)"
    )
    conn.executemany(
        "INSERT INTO nodes VALUES (?,?,?,?,?,?,?)",
        [
            ("owner", "class", "OrderService", "src/OrderService.java", 1, 8, None),
            ("m1", "method", "query", "src/OrderService.java", 2, 3, "query(Id)"),
            ("m2", "method", "query", "src/OrderService.java", 5, 6, "query(Name)"),
            ("target", "method", "done", "src/Target.java", 1, 1, "done()"),
        ],
    )
    conn.execute(
        "CREATE TABLE edges (id INTEGER PRIMARY KEY, source TEXT, target TEXT, kind TEXT)"
    )
    conn.executemany(
        "INSERT INTO edges(source,target,kind) VALUES (?,?,?)",
        [("owner", "m1", "contains"), ("owner", "m2", "contains")],
    )
    conn.commit()
    conn.close()

    with pytest.raises(TraceResolutionError, match="命中 2 个"):
        resolve_exact_trace(
            tmp_path,
            {"from": "OrderService.query", "to": "done"},
        )
