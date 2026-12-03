"""Spring/Java 调用解析器：只连接可由字段类型与直接接收者调用唯一确定的目标。"""
from __future__ import annotations

from pathlib import Path

from codev_platform.graph.call_resolvers.base import CallResolver
from codev_platform.graph.call_resolvers.spring_java import SpringJavaCallResolver
from codev_platform.graph.schema import EdgeKind, GraphNode, NodeKind


def _endpoint(
    *,
    handler: str = "pageList",
    file: str = "src/ProductController.java",
    controller_file: str | None = None,
) -> GraphNode:
    meta = {"handler": handler}
    if controller_file:
        meta["controller_file"] = controller_file
    return GraphNode(
        id=f"p:backend_endpoint:POST:/{handler}",
        kind=NodeKind.BACKEND_ENDPOINT.value,
        name=handler,
        project_id="p",
        file=file,
        language="java",
        meta=meta,
    )


def _function(
    service_class: str,
    *,
    method: str = "pageList",
    directory: str = "src/service",
) -> GraphNode:
    file = f"{directory}/{service_class}.java"
    return GraphNode(
        id=f"p:backend_function:{file}:{method}",
        kind=NodeKind.BACKEND_FUNCTION.value,
        name=method,
        project_id="p",
        file=file,
        language="java",
    )


def _write(repo: Path, rel: str, source: str) -> None:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")


def test_spring_java_resolver_satisfies_protocol_and_routes_java_nodes(tmp_path):
    resolver = SpringJavaCallResolver()
    endpoint = _endpoint()
    function = _function("ProductServiceImpl")

    assert isinstance(resolver, CallResolver)
    assert resolver.applies(tmp_path, [endpoint, function]) is True
    assert resolver.applies(tmp_path, [endpoint]) is False
    assert resolver.applies(tmp_path, [function]) is False


def test_resolves_direct_injected_field_call_by_declared_type(tmp_path):
    _write(
        tmp_path,
        "src/ProductController.java",
        """
        public class ProductController {
            private final ProductServiceImpl productService;

            public Object pageList(Object query) {
                return productService.pageList(query);
            }

            public Object unrelated(Object query) {
                return otherService.pageList(query);
            }
        }
        """,
    )
    endpoint = _endpoint()
    target = _function("ProductServiceImpl")
    decoy = _function("OtherServiceImpl", directory="src/other")

    edges = SpringJavaCallResolver().resolve(
        tmp_path, "p", [endpoint, target, decoy]
    )

    assert len(edges) == 1
    assert edges[0].source == endpoint.id
    assert edges[0].target == target.id
    assert edges[0].kind == EdgeKind.CALLS.value
    assert edges[0].confidence == 0.95
    assert edges[0].meta == {
        "resolver": "spring_java",
        "receiver_type": "ProductServiceImpl",
        "via_handler": "pageList",
    }


def test_uses_implementation_controller_for_interface_mapping(tmp_path):
    _write(
        tmp_path,
        "src/ProductController.java",
        """
        public class ProductController {
            @Autowired
            private ProductServiceImpl productService;

            public Object save(Object command) {
                return productService.save(command);
            }
        }
        """,
    )
    endpoint = _endpoint(
        handler="save",
        file="src/ProductApi.java",
        controller_file="src/ProductController.java",
    )
    target = _function("ProductServiceImpl", method="save")

    edges = SpringJavaCallResolver().resolve(tmp_path, "p", [endpoint, target])

    assert [edge.target for edge in edges] == [target.id]


def test_duplicate_class_and_method_target_fails_closed(tmp_path):
    _write(
        tmp_path,
        "src/ProductController.java",
        """
        public class ProductController {
            private final ProductServiceImpl productService;
            public Object pageList() { return productService.pageList(); }
        }
        """,
    )
    duplicates = [
        _function("ProductServiceImpl", directory="src/one"),
        _function("ProductServiceImpl", directory="src/two"),
    ]

    edges = SpringJavaCallResolver().resolve(
        tmp_path, "p", [_endpoint(), *duplicates]
    )

    assert edges == []


def test_call_outside_selected_handler_is_not_linked(tmp_path):
    _write(
        tmp_path,
        "src/ProductController.java",
        """
        public class ProductController {
            private final ProductServiceImpl productService;
            public Object health() { return "ok"; }
            public Object pageList() { return productService.pageList(); }
        }
        """,
    )

    edges = SpringJavaCallResolver().resolve(
        tmp_path, "p", [_endpoint(handler="health"), _function("ProductServiceImpl")]
    )

    assert edges == []
