"""RepoScope —— 多根 ingest 仓命名空间(写侧 localize / 读侧 resolve)单测。

纯逻辑(无 IO): 主仓 tag='' 不动既有 id; extra 仓源码节点 id 打 tag，前端/资源 file 同步打 tag，
后端 file 保持仓内路径供 CodeGraph join；边端点同步改写。
"""
from __future__ import annotations


from codev_platform.core.repos import RepoSpec
from codev_platform.graph.repo_scope import RepoScope
from codev_platform.graph.schema import (
    AnalyzerResult,
    EdgeKind,
    GraphEdge,
    GraphNode,
    NodeKind,
)


def _fe(nid: str, file: str) -> GraphNode:
    return GraphNode(id=nid, kind=NodeKind.FRONTEND_MODULE.value, name="x", project_id="p", file=file)


def test_single_repo_is_noop_and_passthrough(tmp_path):
    main = tmp_path / "main"
    scope = RepoScope([main])
    ar = AnalyzerResult(nodes=[_fe("p:frontend_module:src/x.vue", "src/x.vue")])
    scope.localize(ar, main)
    assert ar.nodes[0].id == "p:frontend_module:src/x.vue"   # 单仓: id 一字不变
    assert ar.nodes[0].file == "src/x.vue"
    assert scope.resolve("src/x.vue") == (None, "src/x.vue")  # 无 tag → 透传


def test_main_repo_not_tagged_extra_repo_tagged(tmp_path):
    main, mobile = tmp_path / "web", tmp_path / "mobile"
    scope = RepoScope([main, mobile])
    fe_main = _fe("p:frontend_module:src/index.vue", "src/index.vue")
    scope.localize(AnalyzerResult(nodes=[fe_main]), main)
    assert fe_main.id == "p:frontend_module:src/index.vue"   # 主仓 tag='' → 不动

    fe_mobile = _fe("p:frontend_module:src/index.vue", "src/index.vue")
    scope.localize(AnalyzerResult(nodes=[fe_mobile]), mobile)
    assert fe_mobile.id == "mobile::p:frontend_module:src/index.vue"   # extra 仓打 tag → 与主仓不再撞
    assert fe_mobile.file == "mobile::src/index.vue"
    assert fe_mobile.meta["repo_root"] == str(mobile)


def test_localize_tags_frontend_and_backend_with_file_policy(tmp_path):
    main, mobile = tmp_path / "web", tmp_path / "mobile"
    scope = RepoScope([main, mobile])
    fe = _fe("p:frontend_module:src/index.vue", "src/index.vue")
    api = GraphNode(id="p:frontend_api_call:src/index.vue:GET_X", kind=NodeKind.FRONTEND_API_CALL.value,
                    name="GET_X", project_id="p", file="src/index.vue")
    be = GraphNode(id="p:backend_endpoint:GET:/x", kind=NodeKind.BACKEND_ENDPOINT.value,
                   name="getX", project_id="p", file="C.java")
    edges = [GraphEdge(source=fe.id, target=api.id, kind=EdgeKind.CONTAINS.value),
             GraphEdge(source=api.id, target=be.id, kind=EdgeKind.CALLS_API.value)]
    scope.localize(AnalyzerResult(nodes=[fe, api, be], edges=edges), mobile)
    assert fe.id == "mobile::p:frontend_module:src/index.vue"
    assert api.id == "mobile::p:frontend_api_call:src/index.vue:GET_X"
    assert be.id == "mobile::p:backend_endpoint:GET:/x"
    assert be.file == "C.java"  # 后端 file 留作仓内 CodeGraph join key
    # 前端→前端、前端→后端边都跟随节点 id 改写；linker 按 URL meta 匹配，不依赖原 endpoint id。
    assert edges[0].source == fe.id and edges[0].target == api.id
    assert edges[1].source == api.id and edges[1].target == be.id


def test_nodes_for_repo_keeps_local_sources_and_global_resources(tmp_path):
    main, extra = tmp_path / "main", tmp_path / "extra"
    scope = RepoScope([main, extra])
    main_ep = GraphNode(id="p:backend_endpoint:GET:/x", kind=NodeKind.BACKEND_ENDPOINT.value,
                        name="main", project_id="p", file="C.java")
    extra_ep = GraphNode(id="p:backend_endpoint:GET:/x", kind=NodeKind.BACKEND_ENDPOINT.value,
                         name="extra", project_id="p", file="C.java")
    table = GraphNode(id="p:db_table:t", kind=NodeKind.DB_TABLE.value,
                      name="t", project_id="p")
    scope.localize(AnalyzerResult(nodes=[main_ep]), main)
    scope.localize(AnalyzerResult(nodes=[extra_ep]), extra)

    nodes = [main_ep, extra_ep, table]
    assert scope.nodes_for_repo(nodes, main) == [main_ep, table]
    assert scope.nodes_for_repo(nodes, extra) == [extra_ep, table]


def test_localize_scopes_dynamic_resources_to_their_repo(tmp_path):
    main, extra = tmp_path / "main", tmp_path / "service"
    scope = RepoScope([main, extra])
    resource = GraphNode(
        id="p:resource:sql:query.sql:listOrders",
        kind=NodeKind.RESOURCE.value,
        name="listOrders",
        project_id="p",
        file="query.sql",
    )
    binding = GraphNode(
        id="p:resource_binding:sql:C.java:10:1:listOrders",
        kind=NodeKind.RESOURCE_BINDING.value,
        name="listOrders",
        project_id="p",
        file="C.java",
    )
    edge = GraphEdge(source=binding.id, target=resource.id, kind=EdgeKind.RESOLVES_TO.value)

    scope.localize(AnalyzerResult(nodes=[resource, binding], edges=[edge]), extra)

    assert resource.id.startswith("service::") and resource.file == "service::query.sql"
    assert binding.id.startswith("service::") and binding.file == "service::C.java"
    assert edge.source == binding.id and edge.target == resource.id
    assert resource.meta["repo_tag"] == binding.meta["repo_tag"] == "service"


def test_resolve_roundtrip_and_unknown_tag(tmp_path):
    main, mobile = tmp_path / "web", tmp_path / "mobile"
    scope = RepoScope([main, mobile])
    assert scope.resolve("mobile::src/index.vue") == (mobile, "src/index.vue")  # tagged → 来源仓 + 真实路径
    assert scope.resolve("src/index.vue") == (None, "src/index.vue")      # 无 tag → 透传(单仓/主仓)
    assert scope.resolve("ghost::a.vue") == (None, "ghost::a.vue")        # 未知 tag → 透传(回退遍历全仓)


def test_duplicate_basename_extras_get_unique_tags(tmp_path):
    # 两 extra 仓同 basename 'app' → tag 仓间唯一(第二个缀序号), resolve 各自定位到对的仓。
    a, b = tmp_path / "x" / "app", tmp_path / "y" / "app"
    scope = RepoScope([tmp_path / "main", a, b])
    assert scope.resolve("app::z")[0] == a
    assert scope.resolve("app-2::z")[0] == b


def test_repo_scope_accepts_canonical_repo_specs(tmp_path):
    main, extra = tmp_path / "main", tmp_path / "checkout"
    scope = RepoScope([
        RepoSpec(root=main, is_main=True),
        RepoSpec(root=extra, tag="mobile", source_project_id="mobile-app"),
    ])

    assert scope.tag_for(extra) == "mobile"
    assert scope.resolve("mobile::src/index.vue") == (extra, "src/index.vue")
