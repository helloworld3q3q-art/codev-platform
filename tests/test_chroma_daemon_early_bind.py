"""chroma daemon 端口前置绑定测试（启动编排 + 预热门 + 并发防双载）。

核心保证：HTTP 路径预热不阻塞服务启动（黑窗清零）/ stdio 语义不变（预热后服务）/
预热完成位 finally 必置（失败也放行惰性）/ 预热窗口门生命周期 / ensure 加载串行化。
"""
from __future__ import annotations

import asyncio
import sys
import threading
import time

import pytest

from codev_platform.chroma import _models, _readiness as R
from codev_platform.chroma import server


def test_prewarm_gate_lifecycle():
    assert R.prewarm_done()  # 默认就绪（无预热路径零门控）
    R.begin_prewarm_window()
    assert not R.prewarm_done()
    R.mark_prewarm_done()
    assert R.prewarm_done()


def test_prewarm_startup_marks_done_even_on_failure():
    def boom(*_a, **_k):
        raise RuntimeError("prewarm failed")

    R.begin_prewarm_window()
    import unittest.mock as mock

    with mock.patch.object(server, "prewarm_default_project", boom):
        with pytest.raises(RuntimeError):
            server._prewarm_startup()
    assert R.prewarm_done()  # finally 必置：失败也放行惰性加载
    R.mark_prewarm_done()


def test_main_http_starts_prewarm_in_background(monkeypatch):
    """HTTP 路径：_run_http 立即被调用（不等预热），预热在独立线程 —— 黑窗清零。"""
    record: dict = {}

    def fake_prewarm():
        record["prewarm_thread"] = threading.current_thread().name
        time.sleep(1.0)
        R.mark_prewarm_done()

    async def fake_run_http(_port):
        record["run_http_at"] = time.time()
        record["run_http_thread"] = threading.current_thread().name

    monkeypatch.setattr(server, "_prewarm_startup", fake_prewarm)
    monkeypatch.setattr(server, "_run_http", fake_run_http)
    monkeypatch.setattr(server, "require_managed_mcp_service", lambda *_a: None)
    monkeypatch.setattr(sys, "argv", ["server", "--http"])

    t0 = time.time()
    asyncio.run(server.main())
    elapsed = time.time() - t0

    assert record["run_http_thread"] == "MainThread"
    assert record["prewarm_thread"] == "chroma-prewarm"  # 独立线程
    assert elapsed < 0.7  # 未阻塞等待 1 秒的预热


def test_main_stdio_keeps_sequential_prewarm(monkeypatch, tmp_path):
    """stdio 路径语义不变：预热完成后才服务（spawn 时就绪）。"""
    order: list[str] = []

    def fake_prewarm():
        order.append("prewarm")
        R.mark_prewarm_done()

    async def fake_run_stdio():
        order.append("stdio-ready" if R.prewarm_done() else "stdio-cold")

    monkeypatch.setattr(server, "_prewarm_startup", fake_prewarm)
    monkeypatch.setattr(server, "_run_stdio", fake_run_stdio)
    monkeypatch.setattr(sys, "argv", ["server"])
    monkeypatch.setenv("PLATFORM_DOCS_PREWARM", "true")

    asyncio.run(server.main())
    assert order == ["prewarm", "stdio-ready"]


def test_ensure_model_lock_serializes_loading(monkeypatch):
    """并发防双载：两个线程同时 ensure，加载体串行执行（不重叠）。"""
    entries: list[float] = []

    def slow_loader():
        entries.append(time.time())
        time.sleep(0.3)
        return "model"

    monkeypatch.setattr(_models, "_ensure_model_unlocked", slow_loader)
    threads = [threading.Thread(target=_models._ensure_model) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(entries) == 2
    assert abs(entries[1] - entries[0]) >= 0.25  # 串行：第二个进入时第一个已退出
