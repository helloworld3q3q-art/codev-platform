"""动态资源图模型、SQL 资源与 Java DSContext 适配测试。"""
from __future__ import annotations

from pathlib import Path

from codev_platform.graph.impact import find_table_usage
from codev_platform.graph.ingest import RESOURCE_LINKER_PLUGIN, ingest_project
from codev_platform.graph.resource_binding import link_resource_bindings
from codev_platform.graph.schema import EdgeKind, GraphNode, NodeKind
from codev_platform.graph.store import open_store
from codev_platform.plugins.builtin.sql.java_resource_bindings import (
    scan_java_sql_resource_bindings,
)
from codev_platform.plugins.builtin.sql.resources import scan_sql_resources


PID = "resource-demo"


def _node(
    node_id: str,
    kind: NodeKind,
    key: str,
    *,
    repo_tag: str = "",
) -> GraphNode:
    return GraphNode(
        id=node_id,
        kind=kind.value,
        name=key,
        project_id=PID,
        meta={
            "resource_type": "sql",
            "resource_key": key,
            "namespace": "",
            "repo_tag": repo_tag,
        },
    )


def test_sql_resource_scanner_emits_resource_and_table_access() -> None:
    sql = """\
-- 注册 Key : orderPage
SELECT o.id
FROM demo_order o
JOIN customer c ON c.id = o.customer_id;
"""
    nodes, edges = scan_sql_resources([("sql/OrderPage_CUSTOM_SQL.sql", sql)], PID, set())

    resource = next(node for node in nodes if node.kind == NodeKind.RESOURCE.value)
    assert resource.name == "orderPage"
    assert resource.line == 1
    assert resource.meta["key_source"] == "comment"
    assert {node.name for node in nodes if node.kind == NodeKind.DB_TABLE.value} == {
        "customer",
        "demo_order",
    }
    reads = {edge.target for edge in edges if edge.kind == EdgeKind.READS_TABLE.value}
    assert reads == {f"{PID}:db_table:customer", f"{PID}:db_table:demo_order"}
    assert all(edge.source == resource.id for edge in edges)


def test_sql_resource_scanner_does_not_guess_key_from_filename() -> None:
    nodes, edges = scan_sql_resources(
        [("sql/OrderPage_CUSTOM_SQL.sql", "SELECT * FROM orders")], PID, set()
    )
    assert nodes == []
    assert edges == []


def test_java_binding_scanner_handles_direct_constant_and_one_hop_wrapper() -> None:
    java_srcs = [
        (
            "Keys.java",
            """\
public class Keys {
    public static final String ORDER_PAGE = "orderPage";
}
""",
        ),
        (
            "CommonQueryService.java",
            """\
public class CommonQueryService {
    public Object queryPage(String sqlKey, Object params) {
        return DSContext.customization(sqlKey).select(params);
    }
}
""",
        ),
        (
            "OrderService.java",
            """\
public class OrderService {
    public Object load(Object params) {
        // DSContext.customization("ignoredComment");
        String example = "DSContext.customization(\"ignoredString\")";
        return commonQueryService.queryPage(Keys.ORDER_PAGE, params);
    }

    public Object count() {
        return DSContext.customization("orderCount").select();
    }
}
""",
        ),
    ]

    nodes, edges = scan_java_sql_resource_bindings(java_srcs, PID)

    bindings = {
        node.name: node for node in nodes if node.kind == NodeKind.RESOURCE_BINDING.value
    }
    assert set(bindings) == {"orderPage", "orderCount"}
    assert bindings["orderPage"].meta["binding_kind"] == "wrapper"
    assert bindings["orderPage"].meta["via_method"] == "queryPage"
    assert bindings["orderPage"].meta["key_source"] == "constant"
    assert bindings["orderCount"].meta["binding_kind"] == "direct"
    assert bindings["orderCount"].meta["key_source"] == "literal"
    functions = {node.name for node in nodes if node.kind == NodeKind.BACKEND_FUNCTION.value}
    assert functions == {"load", "count"}
    assert {edge.kind for edge in edges} == {EdgeKind.USES_RESOURCE.value}
    assert sorted(edge.confidence for edge in edges) == [0.9, 1.0]


def test_resource_linker_reports_unresolved_and_ambiguous_without_cross_repo_links() -> None:
    unique_resource = _node("resource-main", NodeKind.RESOURCE, "unique")
    unique_binding = _node("binding-main", NodeKind.RESOURCE_BINDING, "unique")
    unresolved = _node("binding-missing", NodeKind.RESOURCE_BINDING, "missing")
    duplicate_a = _node("resource-a", NodeKind.RESOURCE, "duplicate")
    duplicate_b = _node("resource-b", NodeKind.RESOURCE, "duplicate")
    ambiguous = _node("binding-duplicate", NodeKind.RESOURCE_BINDING, "duplicate")
    extra_resource = _node(
        "resource-extra", NodeKind.RESOURCE, "unique", repo_tag="service"
    )

    linked = link_resource_bindings([
        unique_resource,
        unique_binding,
        unresolved,
        duplicate_a,
        duplicate_b,
        ambiguous,
        extra_resource,
    ])

    unique_edges = [edge for edge in linked.edges if edge.source == unique_binding.id]
    assert [(edge.target, edge.confidence) for edge in unique_edges] == [
        (unique_resource.id, 1.0)
    ]
    ambiguous_edges = [edge for edge in linked.edges if edge.source == ambiguous.id]
    assert {edge.target for edge in ambiguous_edges} == {duplicate_a.id, duplicate_b.id}
    assert all(edge.confidence == 0.5 for edge in ambiguous_edges)
    assert linked.unresolved_binding_ids == [unresolved.id]
    assert linked.ambiguous_binding_ids == [ambiguous.id]


def _write_resource_fixture(repo: Path) -> None:
    sql_dir = repo / "src" / "main" / "resources" / "sql"
    java_dir = repo / "src" / "main" / "java" / "demo"
    sql_dir.mkdir(parents=True)
    java_dir.mkdir(parents=True)
    (sql_dir / "OrderPage_CUSTOM_SQL.sql").write_text(
        "-- 注册 Key : orderPage\nSELECT id FROM orders;\n",
        encoding="utf-8",
    )
    (java_dir / "Keys.java").write_text(
        'public class Keys { public static final String ORDER_PAGE = "orderPage"; }\n',
        encoding="utf-8",
    )
    (java_dir / "CommonQueryService.java").write_text(
        """\
public class CommonQueryService {
    public Object queryPage(String sqlKey, Object params) {
        return DSContext.customization(sqlKey).select(params);
    }
}
""",
        encoding="utf-8",
    )
    (java_dir / "OrderService.java").write_text(
        """\
public class OrderService {
    public Object load(Object params) {
        return commonQueryService.queryPage(Keys.ORDER_PAGE, params);
    }
}
""",
        encoding="utf-8",
    )


def test_ingest_links_java_binding_through_sql_resource_to_table(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _write_resource_fixture(repo)
    store_path = tmp_path / "graph.sqlite"

    report = ingest_project(repo, PID, store_path=store_path, extra_repos=[])

    assert report.summaries[RESOURCE_LINKER_PLUGIN] == {
        "resolves_to_edges": 1,
        "unresolved_bindings": 0,
        "ambiguous_bindings": 0,
    }
    store = open_store(PID, path=store_path)
    try:
        graph = store.load_graph(PID)
        usage = find_table_usage(store, PID, "orders", certain_only=True)
    finally:
        store.close()
    kinds = {node.kind for node in graph.nodes}
    assert NodeKind.RESOURCE.value in kinds
    assert NodeKind.RESOURCE_BINDING.value in kinds
    assert any(edge.kind == EdgeKind.USES_RESOURCE.value for edge in graph.edges)
    assert any(edge.kind == EdgeKind.RESOLVES_TO.value for edge in graph.edges)
    backend = usage["usage"]["byLayer"]["backend"]
    assert any(item["kind"] == NodeKind.BACKEND_FUNCTION.value and item["name"] == "load"
               for item in backend)
