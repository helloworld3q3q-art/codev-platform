#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""codev-platform MCP 冷启动预热（Windows 登录/维护后一键转热全部代码后端）.

用法:
    python scripts/mcp_warmup.py [--timeout 180]

设计:
- 触发 WSL 启动(幂等) —— systemd 会拉起全部平台服务;
- 轮询 4 个 MCP 端点 /healthz 就绪;
- 对每个已登记项目向 codegraph MCP 发一次轻查询(codegraph_search fan-out
  会并行触达该项目全部关联仓后端)。冷态返回超时/异常也算预热已触发 ——
  服务端会脱离调用方在 90 秒内完成追赶同步转热,故本脚本是 fire-and-forget,
  任何失败不影响服务本身。

安全: token 只从环境变量 CODEV_PLATFORM_MCP_TOKEN 读取,绝不打印、绝不落盘。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

# Windows 计划任务/无 UTF-8 控制台下 stdout 默认 cp1252,打中文会 UnicodeEncodeError 崩溃
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

MCP_PORTS = {"platform-docs": 19083, "agent-memory": 19087, "codegraph": 19091, "graph": 19092}
CODEGRAPH_PORT = 19091


def log(msg: str) -> None:
    print(f"[warmup] {msg}", flush=True)


def trigger_wsl_boot() -> None:
    if os.name != "nt":
        return
    try:
        subprocess.run(["wsl", "--", "true"], timeout=60, capture_output=True)
        log("WSL 启动触发完成(幂等)")
    except Exception as exc:  # noqa: BLE001 - 预热不因触发失败而中止
        log(f"WSL 启动触发异常(继续尝试连接): {type(exc).__name__}")


def wait_ready(ports: list[int], timeout_sec: float) -> bool:
    deadline = time.time() + timeout_sec
    pending = set(ports)
    while pending and time.time() < deadline:
        for port in list(pending):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=5) as resp:
                    if resp.status == 200:
                        pending.discard(port)
            except Exception:  # noqa: BLE001 - 未就绪是常态,继续轮询
                pass
        if pending:
            time.sleep(3)
    log(f"端点就绪 {sorted(set(ports) - pending)} / 未就绪 {sorted(pending)}")
    return not pending


def project_ids() -> list[str]:
    names: set[str] = set()
    cfg = Path.home() / ".codev-platform" / "config.json"
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
        names.update((data.get("projects") or {}).keys())
    except Exception:  # noqa: BLE001 - 配置缺失时退化为 platform_meta 枚举
        pass
    meta_dir = Path(__file__).resolve().parents[1] / "platform_meta" / "projects"
    if meta_dir.is_dir():
        names.update(p.name for p in meta_dir.iterdir() if p.is_dir() and not p.name.startswith("."))
    return sorted(n for n in names if n != "__pycache__")


def warm_project(port: int, token: str, project_id: str) -> str:
    """一次 tools/call = fan-out 触达该项目全部关联仓后端;返回过程描述。"""

    def rpc(payload: dict, session: str | None = None) -> tuple[str | None, str]:
        url = f"http://127.0.0.1:{port}/mcp?project_id={project_id}"
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json, text/event-stream")
        req.add_header("Authorization", "Bearer " + token)
        if session:
            req.add_header("Mcp-Session-Id", session)
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.headers.get("Mcp-Session-Id"), resp.read().decode("utf-8", "replace")

    sid, _ = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "codev-warmup", "version": "1.0"}}})
    rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
    _, body = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                   "params": {"name": "codegraph_search",
                              "arguments": {"query": "warmup", "limit": 1}}}, sid)
    return "ok" if body.strip() else "triggered(empty)"


def main() -> int:
    parser = argparse.ArgumentParser(description="codev-platform MCP/codegraph 冷启动预热")
    parser.add_argument("--timeout", type=int, default=180, help="端点就绪等待上限(秒)")
    parser.add_argument("--no-wsl", action="store_true", help="跳过 WSL 启动触发(服务已知在跑时)")
    args = parser.parse_args()

    token = os.environ.get("CODEV_PLATFORM_MCP_TOKEN") or ""
    if not token:
        log("FATAL: 环境变量 CODEV_PLATFORM_MCP_TOKEN 未设置,无法预热")
        return 1

    if not args.no_wsl:
        trigger_wsl_boot()
    if not wait_ready(list(MCP_PORTS.values()), args.timeout):
        log("WARN: 部分端点未就绪,继续预热可用端点")

    results: list[str] = []
    for pid in project_ids():
        try:
            state = warm_project(CODEGRAPH_PORT, token, pid)
        except Exception as exc:  # noqa: BLE001 - 冷态超时/暂态失败也算已触发
            state = f"triggered({type(exc).__name__})"
        results.append(f"{pid}={state}")
        log(f"预热 {pid} -> {state}")
    log("done: " + ", ".join(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
