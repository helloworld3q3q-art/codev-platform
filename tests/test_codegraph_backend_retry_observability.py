"""codegraph 后端瞬时失败重试 + 退出观测测试（2026-12-02 同事复测残留问题的契约回归）。

背景：后端死在调用中途时，既有重试条件 `not be.alive` 因死亡收尾竞态漏接 → 裸错外抛
（复测实证的瞬时 upstream_unavailable）；且正常收场不留日志 → 死因无法尸检。
契约：首遇异常即重试一发（只读幂等）；draining 不重试；会话收场三态各留一行日志。
"""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from codev_platform.codegraph import server as cg_server
from codev_platform.codegraph.backend_session import CodegraphBackend
from codev_platform.codegraph.backend_session import CodegraphBackendDrainingError


def test_call_backend_first_exception_retries_once_then_succeeds():
    """核心断言：alive=True（死亡收尾竞态）也必须重试。"""

    class FlakyBackend:
        alive = True  # 旧条件在此竞态下漏接
        calls = 0

        async def request(self, _kind, _name, _args):
            FlakyBackend.calls += 1
            if FlakyBackend.calls == 1:
                raise RuntimeError("broken pipe")
            return "ok"

    result = asyncio.run(
        cg_server._call_backend(FlakyBackend(), "demo", "codegraph_search", {})
    )
    assert result == "ok"
    assert FlakyBackend.calls == 2


def test_call_backend_two_exceptions_raise_after_exactly_one_retry():
    class DeadBackend:
        alive = False
        calls = 0

        async def request(self, _kind, _name, _args):
            DeadBackend.calls += 1
            raise RuntimeError("broken pipe")

    with pytest.raises(RuntimeError):
        asyncio.run(cg_server._call_backend(DeadBackend(), "demo", "codegraph_search", {}))
    assert DeadBackend.calls == 2  # 恰好重试一发，不放大


def test_call_backend_draining_still_early_returns_without_retry():
    class DrainingBackend:
        alive = True
        calls = 0

        async def request(self, _kind, _name, _args):
            DrainingBackend.calls += 1
            raise CodegraphBackendDrainingError("draining")

    result = asyncio.run(
        cg_server._call_backend(DrainingBackend(), "demo", "codegraph_search", {})
    )
    assert result.isError is True
    assert DrainingBackend.calls == 1  # draining 语义不变：不重试


def _bare_backend(messages: list[str]) -> CodegraphBackend:
    """免端口构造：只留观测日志相关最小面。"""
    be = object.__new__(CodegraphBackend)
    be.pid = "demo-workspace:demo-web"
    be.repo = "/tmp/repo"
    be._cold_request_active = False

    async def _noop(*_args, **_kwargs):
        return None

    be._ports = SimpleNamespace(
        logger=messages.append,
        operation_lease=lambda _repo: nullcontext(),
    )
    be._inbox = SimpleNamespace(close=_noop, open=_noop)
    be._require_writer_absent = _noop
    return be


def test_drain_leaves_log_line():
    messages: list[str] = []
    be = _bare_backend(messages)
    be._confirm_writer_intent = lambda _w, _r: None
    asyncio.run(be._begin_drain(object()))
    assert any("draining (writer intent)" in m for m in messages)


def test_normal_session_end_leaves_log_line():
    messages: list[str] = []
    be = _bare_backend(messages)

    async def _no_session():
        return None

    be._run_stdio_session = _no_session
    be._startup = SimpleNamespace(mark_failed=lambda _e: None)
    asyncio.run(be._run())
    assert any("session ended" in m for m in messages)


def test_error_death_keeps_existing_exit_log():
    messages: list[str] = []
    be = _bare_backend(messages)

    async def _boom():
        raise RuntimeError("child died")

    be._run_stdio_session = _boom
    be._startup = SimpleNamespace(mark_failed=lambda _e: None)
    asyncio.run(be._run())
    assert any("worker exit" in m and "child died" in m for m in messages)
