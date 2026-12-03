from __future__ import annotations

from pathlib import Path

import pytest

from codev_platform.core.repos import RepoSpec
from codev_platform.graph.impact import search_nodes
from codev_platform.graph.schema import AnalyzerResult, GraphNode, NodeKind
from codev_platform.graph.store import open_store
from codev_platform.recall import service
from codev_platform.recall.repo_scope import RecallRepoScope, resolve_recall_repo


def _specs(tmp_path: Path) -> list[RepoSpec]:
    main = tmp_path / "main"
    backend = tmp_path / "backend"
    main.mkdir()
    backend.mkdir()
    return [
        RepoSpec(main, is_main=True, source_project_id="frontend-project"),
        RepoSpec(
            backend,
            tag="backend",
            source_project_id="backend-project",
        ),
    ]


def test_resolves_stable_repo_labels_without_exposing_paths(tmp_path: Path) -> None:
    specs = _specs(tmp_path)

    assert resolve_recall_repo("p", "main", specs=specs).tag == ""
    assert resolve_recall_repo("p", "backend", specs=specs).tag == "backend"
    assert resolve_recall_repo("p", "backend-project", specs=specs).tag == "backend"

    with pytest.raises(ValueError) as error:
        resolve_recall_repo("p", "missing", specs=specs)
    message = str(error.value)
    assert "main" in message and "backend-project" in message
    assert str(tmp_path) not in message


def test_graph_search_applies_repo_scope_before_limit(tmp_path: Path) -> None:
    store = open_store("p", path=tmp_path / "graph.sqlite")
    try:
        nodes = [
            GraphNode(
                id="main",
                kind=NodeKind.BACKEND_FUNCTION,
                name="queryOrders",
                project_id="p",
                meta={"repo_tag": ""},
            ),
            GraphNode(
                id="backend::query",
                kind=NodeKind.BACKEND_FUNCTION,
                name="queryOrders",
                project_id="p",
                meta={"repo_tag": "backend"},
            ),
        ]
        store.upsert_result("p", AnalyzerResult(nodes=nodes, plugin="test"))

        result = search_nodes(
            store,
            "p",
            "queryOrders",
            limit=1,
            repo_tag="backend",
        )

        assert [hit["id"] for hit in result["hits"]] == ["backend::query"]
    finally:
        store.close()


def test_recall_service_passes_same_scope_to_every_lane(tmp_path: Path, monkeypatch) -> None:
    specs = _specs(tmp_path)
    monkeypatch.setattr(
        "codev_platform.recall.repo_scope.project_repo_specs",
        lambda _project_id: specs,
    )
    seen: list[RecallRepoScope] = []

    def lane(*args):
        seen.append(args[3])
        return None, {}

    monkeypatch.setattr(service, "_graph_lane", lane)
    monkeypatch.setattr(service, "_codegraph_lane", lane)
    monkeypatch.setattr(service, "_vector_lane", lane)

    assert service.recall_code("query", "p", repo="backend-project") == []
    assert len(seen) == 3
    assert all(scope.tag == "backend" for scope in seen)


def test_codegraph_lane_queries_only_selected_repo(tmp_path: Path, monkeypatch) -> None:
    specs = _specs(tmp_path)
    dbs = []
    for spec in specs:
        db = spec.root / ".codegraph" / "codegraph.db"
        db.parent.mkdir()
        db.touch()
        dbs.append((spec, db))
    monkeypatch.setattr(
        "codev_platform.core.repos.project_codegraph_dbs",
        lambda _project_id: dbs,
    )
    opened: list[Path] = []

    class Client:
        def __init__(self, *, db_path):
            opened.append(Path(db_path))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

        def search(self, *_args, **_kwargs):
            return [{"id": "query", "name": "query", "kind": "method", "filePath": "Q.java"}]

    monkeypatch.setattr(
        "codev_platform.web.integrations.codegraph_client.CodegraphClient",
        Client,
    )
    scope = RecallRepoScope(specs[1], "backend")

    lane, _details = service._codegraph_lane("p", "query", 10, scope)

    assert lane is not None and lane.ranked == ["backend::query"]
    assert opened == [dbs[1][1]]
