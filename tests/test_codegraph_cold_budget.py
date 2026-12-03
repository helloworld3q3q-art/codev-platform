"""codegraph 冷启动/请求预算配置解析测试 —— 默认值 / 钳位 / fail-safe / server 全局初值。

钉死的回归场景（2026-12-02 外部实证）：30s 调用超时与 5s 冷首响两堵墙必须不再存在。
"""
from __future__ import annotations

from codev_platform.codegraph.cold_budget import (
    DEFAULT_COLD_COMPLETION_TIMEOUT_SEC,
    DEFAULT_COLD_INITIAL_RESPONSE_TIMEOUT_SEC,
    DEFAULT_REQUEST_TIMEOUT_SEC,
    cold_budget_settings_from_config,
)


def test_defaults_from_empty_config():
    s = cold_budget_settings_from_config({})
    assert s.request_timeout_sec == DEFAULT_REQUEST_TIMEOUT_SEC == 120.0
    assert (
        s.cold_initial_response_timeout_sec
        == DEFAULT_COLD_INITIAL_RESPONSE_TIMEOUT_SEC
        == 90.0
    )
    assert s.cold_completion_timeout_sec == DEFAULT_COLD_COMPLETION_TIMEOUT_SEC == 300.0


def test_custom_values_honored():
    s = cold_budget_settings_from_config(
        {
            "codegraph": {
                "request_timeout_sec": 60,
                "cold_initial_response_timeout_sec": 30,
                "cold_completion_timeout_sec": 120,
            }
        }
    )
    assert s.request_timeout_sec == 60.0
    assert s.cold_initial_response_timeout_sec == 30.0
    assert s.cold_completion_timeout_sec == 120.0


def test_values_clamped_to_bounds():
    s = cold_budget_settings_from_config(
        {
            "codegraph": {
                "request_timeout_sec": 99999,
                "cold_initial_response_timeout_sec": 1,
                "cold_completion_timeout_sec": 99999,
            }
        }
    )
    assert s.request_timeout_sec == 600.0
    assert s.cold_initial_response_timeout_sec == 5.0
    assert s.cold_completion_timeout_sec == 3600.0


def test_invalid_types_fail_safe():
    s = cold_budget_settings_from_config(
        {
            "codegraph": {
                "request_timeout_sec": "abc",
                "cold_initial_response_timeout_sec": None,
                "cold_completion_timeout_sec": [1],
            }
        }
    )
    assert s.request_timeout_sec == DEFAULT_REQUEST_TIMEOUT_SEC
    assert (
        s.cold_initial_response_timeout_sec == DEFAULT_COLD_INITIAL_RESPONSE_TIMEOUT_SEC
    )
    assert s.cold_completion_timeout_sec == DEFAULT_COLD_COMPLETION_TIMEOUT_SEC


def test_server_globals_default_to_relaxed_budget():
    """server.py 全局初值必须是放宽后的预算（不依赖 run_http 是否跑过）。"""
    from codev_platform.codegraph import server as cg_server

    assert cg_server._FANOUT_CALL_TIMEOUT_SEC == DEFAULT_REQUEST_TIMEOUT_SEC
    assert (
        cg_server._COLD_INITIAL_RESPONSE_TIMEOUT_SEC
        == DEFAULT_COLD_INITIAL_RESPONSE_TIMEOUT_SEC
    )
    assert (
        cg_server._BACKEND_COLD_COMPLETION_TIMEOUT_SEC
        == DEFAULT_COLD_COMPLETION_TIMEOUT_SEC
    )


def test_apply_cold_budget_overrides_globals():
    from codev_platform.codegraph import server as cg_server

    cg_server._apply_cold_budget(
        {
            "codegraph": {
                "request_timeout_sec": 60,
                "cold_initial_response_timeout_sec": 30,
                "cold_completion_timeout_sec": 120,
            }
        }
    )
    try:
        assert cg_server._FANOUT_CALL_TIMEOUT_SEC == 60.0
        assert cg_server._COLD_INITIAL_RESPONSE_TIMEOUT_SEC == 30.0
        assert cg_server._BACKEND_COLD_COMPLETION_TIMEOUT_SEC == 120.0
    finally:
        cg_server._apply_cold_budget({})
