"""前端 API 使用归因引擎 (api_usage): 页面源码引用某 url_registry 常量名 → 精确 uses_api 边。

覆盖: 常量引用、服务方法直接调用、按 import 来源消歧、排除声明文件、歧义 fail-closed、
噪声名不匹配及读源每文件一次。
"""
from __future__ import annotations

from pathlib import Path

from codev_platform.graph.impact import find_api_callers, find_page_dependencies
from codev_platform.graph.ingest import (
    FRONTEND_API_USAGE_PLUGIN,
    IngestFailure,
    IngestReport,
    _frontend_api_usage_pass,
)
from codev_platform.graph.repo_scope import RepoScope
from codev_platform.graph.schema import AnalyzerResult
from codev_platform.graph.schema import EdgeKind, GraphEdge, GraphNode, NodeKind
from codev_platform.graph.store import open_store
from codev_platform.plugins.builtin._stack_scan.api_usage import resolve_api_usage_edges

_PID = "t"


def _api(name, file, *, registry=True):
    meta = {"url": "/x/" + name, "url_registry": True} if registry else {"url": "/x/" + name}
    return GraphNode(id=f"{_PID}:frontend_api_call:{file}:{name}", kind=NodeKind.FRONTEND_API_CALL.value,
                     name=name, project_id=_PID, file=file, meta=meta)


def _comp(file):
    return GraphNode(id=f"{_PID}:frontend_component:{file}", kind=NodeKind.FRONTEND_COMPONENT.value,
                     name=file.split("/")[-1], project_id=_PID, file=file)


def _scoped(node: GraphNode, tag: str) -> GraphNode:
    node.id = f"{tag}::{node.id}"
    node.file = f"{tag}::{node.file}"
    node.meta = {**(node.meta or {}), "repo_tag": tag}
    return node


def test_const_reference_attributes_to_using_page_only():
    nodes = [
        _api("PICK_CHECK_TURN", "common/js/URL.js"),
        _comp("common/js/URL.js"),
        _comp("pages/scan.vue"),
        _comp("pages/other.vue"),
    ]
    src = {
        "common/js/URL.js": "export const PICK_CHECK_TURN = SUFFIX + 'task/check/container';",
        "pages/scan.vue": "var url = URLRoot.PICK_CHECK_TURN.stringFormat(a, b);",
        "pages/other.vue": "var x = URLRoot.SOMETHING_ELSE;",   # 没引用该常量
    }
    edges = resolve_api_usage_edges(nodes, lambda f: src.get(f, ""))
    # 只有 scan.vue 命中; 声明文件 URL.js 自身排除; other.vue 不命中
    assert len(edges) == 1
    e = edges[0]
    assert e.kind == EdgeKind.USES_API.value
    assert e.source == f"{_PID}:frontend_component:pages/scan.vue"
    assert e.target == f"{_PID}:frontend_api_call:common/js/URL.js:PICK_CHECK_TURN"


def test_noise_short_names_not_matched():
    # minified bundle 的噪声名(单字母 / urls)不当常量, 否则满仓乱匹配假边。
    nodes = [
        _api("j", "static/index.min.js"),
        _api("urls", "static/index.min.js"),
        _comp("pages/a.vue"),
    ]
    src = {"pages/a.vue": "let j = 1; const urls = [];"}   # 含 j / urls 但它们不是真常量
    assert resolve_api_usage_edges(nodes, lambda f: src.get(f, "")) == []


def test_service_method_direct_call_attributes_to_page():
    nodes = [
        _api("GET_STOCK", "src/api/stockapi.ts", registry=False),
        _comp("src/views/stock.vue"),
    ]
    src = {"src/views/stock.vue": "import { GET_STOCK } from '../api/stockapi'; GET_STOCK();"}
    edges = resolve_api_usage_edges(nodes, lambda f: src.get(f, ""))
    assert len(edges) == 1
    assert edges[0].source == f"{_PID}:frontend_component:src/views/stock.vue"
    assert edges[0].target == f"{_PID}:frontend_api_call:src/api/stockapi.ts:GET_STOCK"
    assert edges[0].meta == {"resolver": "service_method_call"}


def test_service_method_import_without_call_is_not_attributed():
    nodes = [
        _api("queryOrders", "src/api/orders.ts", registry=False),
        _comp("src/views/orders.vue"),
    ]
    src = {"src/views/orders.vue": "import { queryOrders } from '../api/orders';"}
    assert resolve_api_usage_edges(nodes, lambda f: src.get(f, "")) == []


def test_local_same_name_call_without_import_is_not_attributed():
    nodes = [
        _api("queryOrders", "src/api/orders.ts", registry=False),
        _comp("src/views/orders.vue"),
    ]
    src = {
        "src/views/orders.vue": "function queryOrders() { return []; } queryOrders();"
    }
    assert resolve_api_usage_edges(nodes, lambda f: src.get(f, "")) == []


def test_service_method_import_alias_resolves_exported_name():
    nodes = [
        _api("queryOrders", "src/api/orders.ts", registry=False),
        _comp("src/views/orders.vue"),
    ]
    src = {
        "src/views/orders.vue": (
            "import { queryOrders as loadOrders } from '../api/orders'; loadOrders();"
        )
    }
    edges = resolve_api_usage_edges(nodes, lambda f: src.get(f, ""))
    assert len(edges) == 1
    assert edges[0].target.endswith(":queryOrders")


def test_duplicate_service_method_name_resolves_by_relative_import_source():
    nodes = [
        _api("queryPage", "src/api/orders.ts", registry=False),
        _api("queryPage", "src/api/users.ts", registry=False),
        _comp("src/views/orders.vue"),
    ]
    src = {
        "src/views/orders.vue": (
            "import { queryPage as fetchOrders } from '../api/orders'; "
            "fetchOrders();"
        )
    }
    edges = resolve_api_usage_edges(nodes, lambda f: src.get(f, ""))

    assert len(edges) == 1
    assert edges[0].target == f"{_PID}:frontend_api_call:src/api/orders.ts:queryPage"


def test_duplicate_service_method_name_resolves_src_alias_and_multiline_import():
    target = _api("pageList", "src/api/dip/dsm/JusServiceProduct.ts", registry=False)
    nodes = [
        _api("pageList", "src/api/dip/dsm/JusCsConfig.ts", registry=False),
        _api("pageList", "src/api/dip/dsm/JusCsOffice.ts", registry=False),
        target,
        _comp("src/views/ops/serviceProduct/ServiceProductManage.vue"),
    ]
    source = """
        import {
          pageList,
          updateEnableStatus,
        } from '@/api/dip/dsm/JusServiceProduct'
        const result = await pageList(query)
    """

    edges = resolve_api_usage_edges(nodes, lambda file: source if file.endswith(".vue") else "")

    assert len(edges) == 1
    assert edges[0].target == target.id


def test_duplicate_service_method_name_with_unresolved_module_fails_closed():
    nodes = [
        _api("queryPage", "src/api/orders.ts", registry=False),
        _api("queryPage", "src/api/users.ts", registry=False),
        _comp("src/views/orders.vue"),
    ]
    source = "import { queryPage } from '@services'; queryPage();"

    assert resolve_api_usage_edges(nodes, lambda _file: source) == []


def test_import_source_disambiguation_flows_through_impact_queries(tmp_path):
    page = _comp("src/views/ops/serviceProduct/ServiceProductManage.vue")
    target_api = _api(
        "pageList", "src/api/dip/dsm/JusServiceProduct.ts", registry=False
    )
    endpoint = GraphNode(
        id=f"{_PID}:backend_endpoint:POST:/jus/serviceProduct/pageList",
        kind=NodeKind.BACKEND_ENDPOINT.value,
        name="pageList",
        project_id=_PID,
        file="server/JusMdmServiceProductController.java",
        meta={"url": "/jus/serviceProduct/pageList", "http_method": "POST"},
    )
    nodes = [
        _api("pageList", "src/api/dip/dsm/JusCsConfig.ts", registry=False),
        _api("pageList", "src/api/dip/dsm/JusCsOffice.ts", registry=False),
        target_api,
        page,
        endpoint,
    ]
    source = (
        "import { pageList } from '@/api/dip/dsm/JusServiceProduct'; "
        "await pageList(query);"
    )
    usage_edges = resolve_api_usage_edges(
        nodes, lambda file: source if file == page.file else ""
    )
    edges = usage_edges + [
        GraphEdge(
            source=target_api.id,
            target=endpoint.id,
            kind=EdgeKind.CALLS_API.value,
        )
    ]
    store = open_store(_PID, path=tmp_path / "impact.sqlite")
    try:
        store.upsert_result(
            _PID,
            AnalyzerResult(nodes=nodes, edges=edges, plugin="fixture.service_product"),
        )

        callers = find_api_callers(store, _PID, endpoint.id)
        caller_ids = {item["id"] for item in callers["callers"]}
        dependencies = find_page_dependencies(store, _PID, page.id)
        dependency_ids = {
            item["id"]
            for items in dependencies["dependsOn"]["byLayer"].values()
            for item in items
        }

        assert caller_ids == {target_api.id, page.id}
        assert {target_api.id, endpoint.id} <= dependency_ids
    finally:
        store.close()


def test_const_reference_same_name_isolated_by_repo():
    web_api = _scoped(_api("GET_ORDER", "common/URL.js"), "web")
    mobile_api = _scoped(_api("GET_ORDER", "common/URL.js"), "mobile")
    web_page = _scoped(_comp("pages/order.vue"), "web")
    mobile_page = _scoped(_comp("pages/order.vue"), "mobile")
    src = {
        web_page.file: "URLRoot.GET_ORDER",
        mobile_page.file: "URLRoot.GET_ORDER",
    }

    edges = resolve_api_usage_edges(
        [web_api, mobile_api, web_page, mobile_page],
        lambda file: src.get(file, ""),
    )

    assert {(edge.source, edge.target) for edge in edges} == {
        (web_page.id, web_api.id),
        (mobile_page.id, mobile_api.id),
    }


def test_service_method_same_name_isolated_by_repo():
    web_api = _scoped(_api("queryOrders", "src/api/orders.ts", registry=False), "web")
    mobile_api = _scoped(_api("queryOrders", "src/api/orders.ts", registry=False), "mobile")
    web_page = _scoped(_comp("src/views/orders.vue"), "web")
    mobile_page = _scoped(_comp("src/views/orders.vue"), "mobile")
    source = "import { queryOrders } from '../api/orders'; queryOrders();"

    edges = resolve_api_usage_edges(
        [web_api, mobile_api, web_page, mobile_page],
        lambda file: source if file in {web_page.file, mobile_page.file} else "",
    )

    assert {(edge.source, edge.target) for edge in edges} == {
        (web_page.id, web_api.id),
        (mobile_page.id, mobile_api.id),
    }


def test_duplicate_registry_constant_in_same_repo_fails_closed():
    nodes = [
        _api("GET_ORDER", "src/api/order-url.ts"),
        _api("GET_ORDER", "src/api/admin-url.ts"),
        _comp("src/views/orders.vue"),
    ]
    src = {"src/views/orders.vue": "URLRoot.GET_ORDER"}

    assert resolve_api_usage_edges(nodes, lambda file: src.get(file, "")) == []


def test_source_read_once_per_file():
    # 驱动应每文件只读一次源码(跨策略共享 token), 不重复 IO。
    nodes = [_api("DATA_DICT", "URL.js"), _comp("URL.js"), _comp("pages/p.vue")]
    reads: list[str] = []

    def reader(f):
        reads.append(f)
        return {"URL.js": "export const DATA_DICT='/x';",
                "pages/p.vue": "URLRoot.DATA_DICT"}.get(f, "")

    resolve_api_usage_edges(nodes, reader)
    assert sorted(reads) == sorted(set(reads))   # 无重复读


def _usage_store(tmp_path: Path):
    store = open_store(_PID, path=tmp_path / "graph.sqlite")
    store.upsert_result(
        _PID,
        AnalyzerResult(
            nodes=[_api("DATA_DICT", "URL.js"), _comp("pages/p.vue")],
            plugin="fake.frontend",
        ),
    )
    return store


def test_ingest_usage_source_read_error_is_structured_failure(tmp_path, monkeypatch):
    (tmp_path / "pages").mkdir()
    source = tmp_path / "pages" / "p.vue"
    source.write_text("URLRoot.DATA_DICT", encoding="utf-8")
    real_read_text = Path.read_text

    def _read_text(path, *args, **kwargs):
        if path == source:
            raise OSError("source secret")
        return real_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _read_text)
    store = _usage_store(tmp_path)
    try:
        report = IngestReport(project_id=_PID)
        _frontend_api_usage_pass(store, _PID, report, [tmp_path], RepoScope([tmp_path]))
        assert report.failures == [
            IngestFailure(
                phase="frontend_api_usage",
                component=FRONTEND_API_USAGE_PLUGIN,
                code="SOURCE_READ_FAILED",
            )
        ]
        assert "source secret" not in repr(report.failures)
    finally:
        store.close()


def test_ingest_usage_missing_source_is_structured_failure(tmp_path):
    store = _usage_store(tmp_path)
    try:
        report = IngestReport(project_id=_PID)
        _frontend_api_usage_pass(store, _PID, report, [tmp_path], RepoScope([tmp_path]))
        assert report.failures == [
            IngestFailure(
                phase="frontend_api_usage",
                component=FRONTEND_API_USAGE_PLUGIN,
                code="SOURCE_READ_FAILED",
            )
        ]
    finally:
        store.close()


def test_ingest_usage_pass_error_is_structured_failure(tmp_path, monkeypatch):
    def _fail_pass(*_args, **_kwargs):
        raise RuntimeError("pass secret")

    monkeypatch.setattr(
        "codev_platform.plugins.builtin._stack_scan.api_usage.resolve_api_usage_edges",
        _fail_pass,
    )
    store = _usage_store(tmp_path)
    try:
        report = IngestReport(project_id=_PID)
        _frontend_api_usage_pass(store, _PID, report, [tmp_path], RepoScope([tmp_path]))
        assert report.failures == [
            IngestFailure(
                phase="frontend_api_usage",
                component=FRONTEND_API_USAGE_PLUGIN,
                code="PASS_FAILED",
            )
        ]
        assert "pass secret" not in repr(report.failures)
    finally:
        store.close()
