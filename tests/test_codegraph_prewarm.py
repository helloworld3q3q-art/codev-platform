"""codegraph server 启动预热组件测试（prewarm.py，纯内存假后端无 IO）。

核心保证：全部槽被预热 / 已热槽跳过 / 单槽失败隔离 / 超时软着陆 /
开关关闭零动作 / 维护门禁整体跳过 / 项目枚举合并 / 配置边界收敛。
"""
from __future__ import annotations

import asyncio

from codev_platform.codegraph.prewarm import (
    PrewarmSettings,
    collect_project_ids,
    prewarm_backends,
    prewarm_settings_from_config,
)


class FakeBackend:
    def __init__(self, *, warmed=False, delay=0.0, raises=False):
        self.warmed = warmed
        self.calls = 0
        self._delay = delay
        self._raises = raises

    async def request(self, kind, name, args):
        self.calls += 1
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._raises:
            raise RuntimeError("boom")
        self.warmed = True
        return None


FAST = PrewarmSettings(enabled=True, timeout_sec=1.0, concurrency=2)


def test_prewarm_warms_all_slots():
    backends = [FakeBackend() for _ in range(3)]
    slots = [(f"r{i}", be) for i, be in enumerate(backends)]
    outcomes = asyncio.run(prewarm_backends(slots, settings=FAST))
    assert set(outcomes.values()) == {"warmed"}
    assert all(be.calls == 1 and be.warmed for be in backends)


def test_prewarm_skips_already_warm():
    warm, cold = FakeBackend(warmed=True), FakeBackend()
    outcomes = asyncio.run(prewarm_backends([("a", warm), ("b", cold)], settings=FAST))
    assert outcomes == {"a": "already-warm", "b": "warmed"}
    assert warm.calls == 0 and cold.calls == 1


def test_prewarm_slot_failure_isolated():
    good1, bad, good2 = FakeBackend(), FakeBackend(raises=True), FakeBackend()
    outcomes = asyncio.run(
        prewarm_backends([("a", good1), ("b", bad), ("c", good2)], settings=FAST)
    )
    assert outcomes == {"a": "warmed", "b": "error", "c": "warmed"}
    assert good1.warmed and good2.warmed


def test_prewarm_timeout_skips_slow_slot():
    slow, fast = FakeBackend(delay=5.0), FakeBackend()
    outcomes = asyncio.run(prewarm_backends([("slow", slow), ("fast", fast)], settings=FAST))
    assert outcomes["slow"] == "timeout"   # 软着陆：不阻塞、不抛出
    assert outcomes["fast"] == "warmed"


def test_prewarm_disabled_no_action():
    be = FakeBackend()
    outcomes = asyncio.run(
        prewarm_backends([("a", be)], settings=PrewarmSettings(enabled=False))
    )
    assert outcomes == {"a": "skipped"}
    assert be.calls == 0


def test_prewarm_gate_blocks_all():
    def gate():
        raise RuntimeError("maintenance")

    a, b = FakeBackend(), FakeBackend()
    outcomes = asyncio.run(
        prewarm_backends([("a", a), ("b", b)], settings=FAST, gate=gate)
    )
    assert set(outcomes.values()) == {"skipped"}
    assert a.calls == 0 and b.calls == 0


def test_collect_project_ids_merges_and_dedupes():
    got = collect_project_ids(["demo-workspace", "demo", " "], ["demo", "demo-app"])
    assert got == ["demo", "demo-workspace", "demo-app"]  # ASCII 序: demo-workspace < demo-app


def test_settings_from_config_bounds_and_toggle():
    settings = prewarm_settings_from_config({})
    assert settings.enabled and settings.timeout_sec == 300.0 and settings.concurrency == 2

    bounded = prewarm_settings_from_config(
        {"codegraph": {"prewarm_timeout_sec": 1, "prewarm_concurrency": 99}}
    )
    assert bounded.timeout_sec == 10.0 and bounded.concurrency == 4

    off = prewarm_settings_from_config({"codegraph": {"prewarm": False}})
    assert off.enabled is False


def test_prewarm_outcomes_keyed_by_label():
    outcomes = asyncio.run(prewarm_backends([], settings=FAST))
    assert outcomes == {}  # 空槽集合 = 零动作
