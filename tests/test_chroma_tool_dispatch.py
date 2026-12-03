"""platform-docs MCP 三工具路由与非搜索 handler 契约。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from codev_platform.chroma import _tools


class _Collection:
    metadata = {"embed_model_name": "demo-model"}

    def __init__(self, file_result: dict | None = None) -> None:
        self.file_result = file_result or {
            "ids": ["docs/a.md#1", "docs/a.md#0"],
            "documents": ["第二段", "第一段"],
            "metadatas": [
                {"category": "doc", "module": "platform", "chunk_index": 1},
                {"category": "doc", "module": "platform", "chunk_index": 0},
            ],
        }
        self.get_calls: list[dict] = []

    def count(self) -> int:
        return 3

    def get(self, **kwargs):
        self.get_calls.append(kwargs)
        if "where" in kwargs:
            return self.file_result
        return {
            "metadatas": [
                {"category": "rule", "module": "platform"},
                {"category": "rule", "module": "platform"},
                {"category": "doc", "module": "web-ui"},
            ]
        }


def _run_tool(monkeypatch, name: str, args: dict, collection: _Collection):
    state = SimpleNamespace(
        collection=collection,
        bm25_index=None,
        init_error=None,
        last_request_at=None,
        active_collection_name="demo__platform_docs",
    )
    requested_projects: list[str] = []
    monkeypatch.setattr(
        _tools,
        "_ensure_project",
        lambda project_id: requested_projects.append(project_id) or state,
    )
    monkeypatch.setattr(_tools, "_projects", {"demo": state, "other": object()})

    token = _tools._current_project_id.set("demo")
    try:
        content = asyncio.run(_tools.call_tool(name, args))
    finally:
        _tools._current_project_id.reset(token)
    return content, state, requested_projects


def test_list_collections_按项目汇总元数据(monkeypatch) -> None:
    collection = _Collection()

    content, state, requested_projects = _run_tool(
        monkeypatch,
        "list_collections",
        {},
        collection,
    )

    payload = json.loads(content[0].text)
    assert payload["project_id"] == "demo"
    assert payload["collection"] == "demo__platform_docs"
    assert payload["collection_metadata"] == {"embed_model_name": "demo-model"}
    assert payload["total_chunks"] == 3
    assert payload["by_category"] == {"rule": 2, "doc": 1}
    assert payload["by_module"] == {"platform": 2, "web-ui": 1}
    assert payload["loaded_projects"] == ["demo", "other"]
    assert collection.get_calls == [{"include": ["metadatas"]}]
    assert requested_projects == ["demo"]
    assert state.last_request_at is not None


def test_get_by_file_保持chunk顺序和元数据(monkeypatch) -> None:
    collection = _Collection()

    content, _state, _requested_projects = _run_tool(
        monkeypatch,
        "get_by_file",
        {"file": "docs/a.md"},
        collection,
    )

    payload = json.loads(content[0].text)
    assert payload == {
        "file": "docs/a.md",
        "chunk_count": 2,
        "chunks": [
            {
                "chunk_index": 0,
                "category": "doc",
                "module": "platform",
                "chunk": "第一段",
            },
            {
                "chunk_index": 1,
                "category": "doc",
                "module": "platform",
                "chunk": "第二段",
            },
        ],
    }
    assert collection.get_calls == [
        {
            "where": {"file": "docs/a.md"},
            "include": ["documents", "metadatas"],
        }
    ]


def test_get_by_file_空路径和缺失文件保留错误code(monkeypatch) -> None:
    collection = _Collection(file_result={"ids": []})

    empty, _state, _requested_projects = _run_tool(
        monkeypatch,
        "get_by_file",
        {"file": "  "},
        collection,
    )
    missing, _state, _requested_projects = _run_tool(
        monkeypatch,
        "get_by_file",
        {"file": "docs/missing.md"},
        collection,
    )

    assert json.loads(empty[0].text)["code"] == "invalid_params"
    assert json.loads(missing[0].text)["code"] == "index_missing"


def test_unknown_tool_保留invalid_params(monkeypatch) -> None:
    content, _state, _requested_projects = _run_tool(
        monkeypatch,
        "unknown_tool",
        {},
        _Collection(),
    )

    payload = json.loads(content[0].text)
    assert payload["code"] == "invalid_params"
    assert "unknown_tool" in payload["error"]
