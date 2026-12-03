from __future__ import annotations

from pathlib import Path

import pytest

from codev_platform.core.repos import RepoSpec
from codev_platform.graph.resource_content import (
    ResourceContentError,
    get_resource_content,
)
from codev_platform.graph.schema import AnalyzerResult, GraphNode, NodeKind


class _Store:
    def __init__(self, nodes: list[GraphNode]) -> None:
        self._result = AnalyzerResult(nodes=nodes, plugin="test")

    def load_graph(self, project_id: str) -> AnalyzerResult:
        return self._result


def _resource(
    node_id: str,
    file: str,
    *,
    key: str = "orderQuery",
    line: int = 2,
    repo_tag: str = "",
) -> GraphNode:
    return GraphNode(
        id=node_id,
        kind=NodeKind.RESOURCE,
        name=key,
        project_id="p",
        file=file,
        line=line,
        language="sql",
        meta={
            "resource_type": "sql",
            "resource_key": key,
            "repo_tag": repo_tag,
        },
    )


def test_reads_bounded_sql_window_from_modeled_resource(tmp_path: Path) -> None:
    source = tmp_path / "sql" / "orders.sql"
    source.parent.mkdir()
    source.write_text("-- header\n-- key: orderQuery\nSELECT *\nFROM orders\n", encoding="utf-8")
    node = _resource("p:resource:orders", "sql/orders.sql")

    result = get_resource_content(
        _Store([node]),
        "p",
        "orderQuery",
        line_count=2,
        repo_specs=[RepoSpec(tmp_path, is_main=True, source_project_id="p")],
    )

    assert result["found"] is True
    assert result["repo"] == "main"
    assert result["startLine"] == 2
    assert result["endLine"] == 3
    assert result["content"] == "     2\t-- key: orderQuery\n     3\tSELECT *"
    assert result["truncated"] is True
    assert result["nextStartLine"] == 4


def test_exact_id_selects_tagged_extra_repo_resource(tmp_path: Path) -> None:
    main = tmp_path / "main"
    extra = tmp_path / "service"
    main.mkdir()
    source = extra / "resources" / "query.sql"
    source.parent.mkdir(parents=True)
    source.write_text("-- key: shared\nSELECT 1;\n", encoding="utf-8")
    main_node = _resource("main-resource", "resources/query.sql", key="shared")
    extra_node = _resource(
        "service::extra-resource",
        "service::resources/query.sql",
        key="shared",
        line=1,
        repo_tag="service",
    )
    specs = [
        RepoSpec(main, is_main=True, source_project_id="p"),
        RepoSpec(extra, tag="service", source_project_id="service-project"),
    ]

    ambiguous = get_resource_content(
        _Store([main_node, extra_node]), "p", "shared", repo_specs=specs
    )
    selected = get_resource_content(
        _Store([main_node, extra_node]),
        "p",
        extra_node.id,
        repo_specs=specs,
    )

    assert ambiguous["found"] is False
    assert {item["id"] for item in ambiguous["ambiguous"]} == {
        main_node.id,
        extra_node.id,
    }
    assert selected["found"] is True
    assert selected["repo"] == "service-project"
    assert "SELECT 1" in selected["content"]


def test_rejects_resource_path_outside_registered_repo(tmp_path: Path) -> None:
    node = _resource("escape", "../outside.sql", line=1)

    with pytest.raises(ResourceContentError, match="路径无效"):
        get_resource_content(
            _Store([node]),
            "p",
            node.id,
            repo_specs=[RepoSpec(tmp_path, is_main=True)],
        )


def test_does_not_treat_unmodeled_path_as_read_authority(tmp_path: Path) -> None:
    secret = tmp_path / "secret.sql"
    secret.write_text("SELECT 'secret';", encoding="utf-8")

    result = get_resource_content(
        _Store([]),
        "p",
        "secret.sql",
        repo_specs=[RepoSpec(tmp_path, is_main=True)],
    )

    assert result == {"found": False, "resourceRef": "secret.sql", "ambiguous": []}


def test_rejects_unbounded_line_count(tmp_path: Path) -> None:
    source = tmp_path / "query.sql"
    source.write_text("SELECT 1;\n", encoding="utf-8")
    node = _resource("query", "query.sql", line=1)

    with pytest.raises(ResourceContentError, match="1..240"):
        get_resource_content(
            _Store([node]),
            "p",
            node.id,
            line_count=241,
            repo_specs=[RepoSpec(tmp_path, is_main=True)],
        )
