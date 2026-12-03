"""多仓 CodeGraph 代理的工具目录选择策略。"""
from __future__ import annotations

import copy
from mcp.types import Tool

# CodeGraph 0.9.7 的稳定 MCP 面。原生 ``tools/list`` 会进入项目初始化，不能
# 作为平台代理的工具发现来源。升级第三方 CodeGraph 时，同步复核这份边界契约即可。
_PROJECT_PATH = {
    "type": "string",
    "description": "Path to a different initialized project.",
}
_STRING = {"type": "string"}
_NUMBER = {"type": "number"}
_BOOLEAN = {"type": "boolean"}


def _input_schema(
    properties: dict[str, dict[str, object]],
    *required: str,
) -> dict[str, object]:
    schema: dict[str, object] = {
        "type": "object",
        "properties": {**properties, "projectPath": _PROJECT_PATH},
    }
    if required:
        schema["required"] = list(required)
    return schema


_COMPATIBILITY_CATALOG = (
    (
        "codegraph_search",
        "Quick symbol search by name. Returns locations only.",
        _input_schema(
            {
                "query": _STRING,
                "kind": {
                    "type": "string",
                    "enum": ["function", "method", "class", "interface", "type", "variable", "route", "component"],
                },
                "limit": {**_NUMBER, "default": 10},
            },
            "query",
        ),
    ),
    (
        "codegraph_context",
        "Primary architecture and code-context lookup for a task.",
        _input_schema(
            {
                "task": _STRING,
                "maxNodes": {**_NUMBER, "default": 20},
                "includeCode": {**_BOOLEAN, "default": True},
            },
            "task",
        ),
    ),
    (
        "codegraph_callers",
        "List functions that call a symbol.",
        _input_schema({"symbol": _STRING, "limit": {**_NUMBER, "default": 20}}, "symbol"),
    ),
    (
        "codegraph_callees",
        "List functions called by a symbol.",
        _input_schema({"symbol": _STRING, "limit": {**_NUMBER, "default": 20}}, "symbol"),
    ),
    (
        "codegraph_impact",
        "List symbols affected by changing a symbol.",
        _input_schema({"symbol": _STRING, "depth": {**_NUMBER, "default": 2}}, "symbol"),
    ),
    (
        "codegraph_node",
        "Get one symbol's location, signature, and callers/callees trail.",
        _input_schema({"symbol": _STRING, "includeCode": {**_BOOLEAN, "default": False}}, "symbol"),
    ),
    (
        "codegraph_explore",
        "Get several related symbols' source grouped by file.",
        _input_schema({"query": _STRING, "maxFiles": {**_NUMBER, "default": 12}}, "query"),
    ),
    (
        "codegraph_status",
        "Inspect CodeGraph index health.",
        _input_schema({}),
    ),
    (
        "codegraph_files",
        "List the indexed file tree and symbol counts.",
        _input_schema(
            {
                "path": _STRING,
                "pattern": _STRING,
                "format": {"type": "string", "enum": ["tree", "flat", "grouped"], "default": "tree"},
                "includeMetadata": {**_BOOLEAN, "default": True},
                "maxDepth": _NUMBER,
            },
        ),
    ),
    (
        "codegraph_trace",
        "Get a call path between two symbols.",
        _input_schema({"from": _STRING, "to": _STRING}, "from", "to"),
    ),
)


def compatibility_catalog() -> list[Tool]:
    """返回不依赖原生 ``tools/list`` 的稳定 CodeGraph 工具契约。"""
    return [
        Tool(name=name, description=description, inputSchema=copy.deepcopy(schema))
        for name, description, schema in _COMPATIBILITY_CATALOG
    ]
__all__ = [
    "compatibility_catalog",
]
