"""gateway client-auth 的远程 MCP 认证头改写。"""
from __future__ import annotations

import argparse
import json

from codev_platform.ops.gateway import cmd_gateway


def _args(repo, *, remove: bool = False) -> argparse.Namespace:
    return argparse.Namespace(
        action="client-auth",
        arg=None,
        org="default",
        projects=None,
        repo=str(repo),
        env="CODEV_PLATFORM_MCP_TOKEN",
        remove=remove,
        base=None,
        query_token=False,
        token=None,
    )


def _servers(repo):
    return json.loads((repo / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]


def test_client_auth_only_injects_remote_mcp_servers(tmp_path) -> None:
    data = {
        "mcpServers": {
            "graph": {
                "type": "sse",
                "url": "http://127.0.0.1:19092/sse?project_id=demo",
            },
            "docs-http": {
                "type": "http",
                "url": "http://127.0.0.1:19083/mcp?project_id=demo",
            },
            "playwright": {"command": "npx", "args": ["@playwright/mcp@latest"]},
            "local-stdio": {"type": "stdio", "command": "local-mcp"},
        }
    }
    (tmp_path / ".mcp.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    assert cmd_gateway(_args(tmp_path)) == 0
    servers = _servers(tmp_path)
    expected = "Bearer ${CODEV_PLATFORM_MCP_TOKEN}"
    assert servers["graph"]["headers"]["Authorization"] == expected
    assert servers["docs-http"]["headers"]["Authorization"] == expected
    assert "headers" not in servers["playwright"]
    assert "headers" not in servers["local-stdio"]


def test_client_auth_remove_cleans_legacy_stdio_header(tmp_path) -> None:
    data = {
        "mcpServers": {
            "local-stdio": {
                "type": "stdio",
                "command": "local-mcp",
                "headers": {"Authorization": "Bearer stale", "X-Keep": "yes"},
            }
        }
    }
    (tmp_path / ".mcp.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    assert cmd_gateway(_args(tmp_path, remove=True)) == 0
    assert _servers(tmp_path)["local-stdio"]["headers"] == {"X-Keep": "yes"}
