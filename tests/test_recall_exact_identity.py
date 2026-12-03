from __future__ import annotations

import sqlite3

from codev_platform.core.repos import RepoSpec
from codev_platform.recall.entity_identity import canonicalize_entities
from codev_platform.recall.fusion import LaneResult
from codev_platform.recall.query_intent import RecallQueryIntent, rank_by_exact_intent
from codev_platform.recall.service import CodeRecallHit, _codegraph_lane, _fuse_and_enrich
from codev_platform.web.integrations.codegraph_client import CodegraphClient


_NODE_COLUMNS = (
    "id, kind, name, qualified_name, file_path, language, start_line, end_line, "
    "start_column, end_column, docstring, signature, visibility, is_exported, "
    "is_async, is_static, is_abstract"
)


def _seed_codegraph(path, nodes: list[tuple]) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE nodes (
            id TEXT, kind TEXT, name TEXT, qualified_name TEXT, file_path TEXT,
            language TEXT, start_line INTEGER, end_line INTEGER,
            start_column INTEGER, end_column INTEGER, docstring TEXT,
            signature TEXT, visibility TEXT, is_exported INTEGER,
            is_async INTEGER, is_static INTEGER, is_abstract INTEGER
        );
        CREATE VIRTUAL TABLE nodes_fts USING
            fts5(id, name, qualified_name, docstring, signature);
        """
    )
    conn.executemany(f"INSERT INTO nodes ({_NODE_COLUMNS}) VALUES ({','.join('?' * 17)})", nodes)
    for rowid, row in enumerate(nodes, start=1):
        conn.execute(
            "INSERT INTO nodes_fts(rowid,id,name,qualified_name,docstring,signature) "
            "VALUES (?,?,?,?,?,?)",
            (rowid, row[0], row[2], row[3], row[10], row[11]),
        )
    conn.commit()
    conn.close()


def _node(node_id: str, kind: str, name: str, file: str, line: int = 1) -> tuple:
    return (
        node_id, kind, name, name, file, "typescript", line, line,
        0, 0, None, None, None, 0, 0, 0, 0,
    )


def test_query_intent_extracts_path_and_preserves_exact_evidence_order():
    intent = RecallQueryIntent.parse(
        "src/views/orders/list/index.vue handleQuery",
    )
    assert intent.path_hints == ("src/views/orders/list/index.vue",)
    assert intent.identifiers == ("handleQuery",)

    hits = [
        CodeRecallHit("noise", 1.0, "handleQuery", "function", "src/other.vue"),
        CodeRecallHit("page", 0.5, "index", "component", "src/views/orders/list/index.vue"),
        CodeRecallHit("target", 0.1, "handleQuery", "function", "src/views/orders/list/index.vue"),
    ]
    assert [hit.ref for hit in rank_by_exact_intent(hits, intent)] == ["target", "page", "noise"]


def test_unique_file_resolution_accepts_absolute_path_and_rejects_ambiguous_suffix(tmp_path):
    db = tmp_path / "codegraph.db"
    _seed_codegraph(
        db,
        [
            _node("target", "function", "handleQuery", "src/views/orders/list/index.vue"),
            _node("other", "function", "handleQuery", "src/views/users/list/index.vue"),
        ],
    )
    with CodegraphClient(db_path=db) as client:
        assert client.resolve_unique_file(
            "/workspace/web/src/views/orders/list/index.vue"
        ) == "src/views/orders/list/index.vue"
        assert client.resolve_unique_file("list/index.vue") is None


def test_exact_path_candidate_precedes_many_same_name_fts_hits(tmp_path, monkeypatch):
    db = tmp_path / "codegraph.db"
    target_file = "src/views/orders/list/index.vue"
    nodes = [
        *[
            _node(f"noise-{index}", "function", "handleQuery", f"src/noise/{index}.vue")
            for index in range(40)
        ],
        _node("target", "function", "handleQuery", target_file, 570),
        _node("component", "component", "index", target_file),
        _node("file", "file", "index.vue", target_file),
    ]
    _seed_codegraph(db, nodes)
    spec = RepoSpec(root=tmp_path, tag="", is_main=True, source_project_id="web")
    monkeypatch.setattr(
        "codev_platform.core.repos.project_codegraph_dbs",
        lambda _project_id: [(spec, db)],
    )
    query = f"{target_file} handleQuery"

    lane, details = _codegraph_lane(
        "project",
        query,
        10,
        intent=RecallQueryIntent.parse(query),
    )

    assert lane is not None
    assert details[lane.ranked[0]]["name"] == "handleQuery"
    assert details[lane.ranked[0]]["file"] == target_file


def test_cross_lane_entities_merge_only_with_unique_codegraph_identity(tmp_path, monkeypatch):
    db = tmp_path / "codegraph.db"
    file = "src/views/orders/list/index.vue"
    _seed_codegraph(
        db,
        [
            _node("component", "component", "index", file),
            _node("file", "file", "index.vue", file),
            _node("function", "function", "handleQuery", file, 570),
        ],
    )
    spec = RepoSpec(root=tmp_path, tag="", is_main=True, source_project_id="web")
    monkeypatch.setattr(
        "codev_platform.recall.entity_identity.project_codegraph_dbs",
        lambda _project_id: [(spec, db)],
    )
    lanes = [
        LaneResult("graph", ["graph-page", "graph-function"]),
        LaneResult("codegraph", ["file", "function"]),
        LaneResult("vector", ["stale-page", "stale-function"]),
    ]
    details_by_lane = {
        "graph": {
            "graph-page": {"name": "index", "kind": "frontend_component", "file": file},
            "graph-function": {"name": "handleQuery", "kind": "backend_function", "file": file},
        },
        "codegraph": {
            "file": {"name": "index.vue", "kind": "file", "file": file},
            "function": {"name": "handleQuery", "kind": "function", "file": file},
        },
        "vector": {
            "stale-page": {"name": "index", "kind": "component", "file": file},
            "stale-function": {"name": "handleQuery", "kind": "function", "file": file},
        },
    }

    normalized, details = canonicalize_entities("project", lanes, details_by_lane)
    hits = _fuse_and_enrich(normalized, details, limit=10)

    assert [lane.ranked for lane in normalized] == [
        ["component", "function"],
        ["component", "function"],
        ["component", "function"],
    ]
    assert {hit.ref: hit.lanes for hit in hits} == {
        "component": ["graph", "codegraph", "vector"],
        "function": ["graph", "codegraph", "vector"],
    }


def test_overloaded_functions_fail_closed_instead_of_merging(tmp_path, monkeypatch):
    db = tmp_path / "codegraph.db"
    file = "src/OrderService.java"
    _seed_codegraph(
        db,
        [
            _node("query-id", "method", "query", file, 10),
            _node("query-name", "method", "query", file, 20),
        ],
    )
    spec = RepoSpec(root=tmp_path, tag="", is_main=True, source_project_id="backend")
    monkeypatch.setattr(
        "codev_platform.recall.entity_identity.project_codegraph_dbs",
        lambda _project_id: [(spec, db)],
    )
    lanes = [
        LaneResult("graph", ["graph-query"]),
        LaneResult("vector", ["stale-query"]),
    ]
    details_by_lane = {
        "graph": {
            "graph-query": {"name": "query", "kind": "backend_function", "file": file},
        },
        "vector": {
            "stale-query": {"name": "query", "kind": "method", "file": file},
        },
    }

    normalized, _details = canonicalize_entities("project", lanes, details_by_lane)

    assert [lane.ranked for lane in normalized] == [["graph-query"], ["stale-query"]]


def test_same_relative_file_in_different_repos_keeps_distinct_identity(tmp_path, monkeypatch):
    main = tmp_path / "main"
    extra = tmp_path / "extra"
    main.mkdir()
    extra.mkdir()
    main_db = main / "codegraph.db"
    extra_db = extra / "codegraph.db"
    file = "src/index.vue"
    _seed_codegraph(main_db, [_node("main-component", "component", "index", file)])
    _seed_codegraph(extra_db, [_node("extra-component", "component", "index", file)])
    specs = [
        RepoSpec(root=main, tag="", is_main=True, source_project_id="main"),
        RepoSpec(root=extra, tag="extra", is_main=False, source_project_id="extra"),
    ]
    monkeypatch.setattr(
        "codev_platform.recall.entity_identity.project_codegraph_dbs",
        lambda _project_id: [(specs[0], main_db), (specs[1], extra_db)],
    )
    lanes = [LaneResult("graph", ["g-main"]), LaneResult("vector", ["v-extra"])]
    details_by_lane = {
        "graph": {"g-main": {"name": "index", "kind": "frontend_component", "file": file}},
        "vector": {
            "v-extra": {
                "name": "index",
                "kind": "component",
                "file": f"extra::{file}",
            },
        },
    }

    normalized, _details = canonicalize_entities("project", lanes, details_by_lane)

    assert [lane.ranked for lane in normalized] == [
        ["main-component"],
        ["extra::extra-component"],
    ]
