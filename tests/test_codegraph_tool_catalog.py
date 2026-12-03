from __future__ import annotations

import asyncio

import pytest

from codev_platform.codegraph import server
from codev_platform.codegraph.tool_catalog import compatibility_catalog


def test_compatibility_catalog_matches_stable_codegraph_surface():
    catalog = compatibility_catalog()

    assert [tool.name for tool in catalog] == [
        "codegraph_search",
        "codegraph_context",
        "codegraph_callers",
        "codegraph_callees",
        "codegraph_impact",
        "codegraph_node",
        "codegraph_explore",
        "codegraph_status",
        "codegraph_files",
        "codegraph_trace",
    ]
    by_name = {tool.name: tool.inputSchema for tool in catalog}
    assert by_name["codegraph_node"]["required"] == ["symbol"]
    assert by_name["codegraph_explore"]["required"] == ["query"]
    assert by_name["codegraph_trace"]["required"] == ["from", "to"]


def test_compatibility_catalog_returns_independent_schemas():
    first, second = compatibility_catalog(), compatibility_catalog()

    first[0].inputSchema["properties"]["query"]["description"] = "mutated"

    assert "description" not in second[0].inputSchema["properties"]["query"]


def test_list_tools_returns_static_contract_without_backend_io(monkeypatch):
    monkeypatch.setattr(server._maintenance_gate, "require_codegraph_request_permitted", lambda: None)
    monkeypatch.setattr(
        server,
        "_backend_slots_for",
        lambda _pid: pytest.fail("工具目录不得构造或预热原生后端"),
    )

    listed = asyncio.run(server.list_tools())

    assert [tool.name for tool in listed] == [tool.name for tool in compatibility_catalog()]


def test_list_tools_still_checks_maintenance_gate(monkeypatch):
    from codev_platform.codegraph import maintenance_gate as codegraph_gate

    def reject_request() -> None:
        raise codegraph_gate.CodegraphMaintenanceGateError("维护门禁拒绝 CodeGraph 请求")

    monkeypatch.setattr(codegraph_gate, "require_codegraph_request_permitted", reject_request)

    assert asyncio.run(server.list_tools()) == []
