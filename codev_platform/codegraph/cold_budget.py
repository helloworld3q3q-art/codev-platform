"""codegraph 冷启动/请求预算配置解析（调用超时 / 冷首响 / 冷补跑），fail-safe 模式。

背景（2026-12-02 外部实证）：首查撞冷启动窗口连报 upstream_unavailable（"响应超时"/
"正在首次同步目标仓"）；连续读取大节点又撞 30s 调用超时。三堵墙即三条预算：

- request_timeout_sec（原 30s）：fan-out 单次调用上限，大节点/排在同步后的请求不够用；
- cold_initial_response_timeout_sec（原 5s）：冷后端首响预算，大仓首同步首查必报错；
- cold_completion_timeout_sec（原 90s）：客户端放弃后服务端后台补跑预算，与预热 300s
  对齐后大仓同步能跑完并置暖，消除"连续多次冷报错"。

解析契约（prewarm_settings_from_config 同款）：非法值/缺省走默认，超范围钳位，
绝不让配置错误拖垮服务。
"""
from __future__ import annotations

from dataclasses import dataclass

from codev_platform.core.config import get as _cfg_get

DEFAULT_REQUEST_TIMEOUT_SEC = 120.0
DEFAULT_COLD_INITIAL_RESPONSE_TIMEOUT_SEC = 90.0
DEFAULT_COLD_COMPLETION_TIMEOUT_SEC = 300.0

_MIN_REQUEST_TIMEOUT_SEC = 10.0
_MAX_REQUEST_TIMEOUT_SEC = 600.0
_MIN_COLD_INITIAL_RESPONSE_TIMEOUT_SEC = 5.0
_MAX_COLD_INITIAL_RESPONSE_TIMEOUT_SEC = 600.0
_MIN_COLD_COMPLETION_TIMEOUT_SEC = 10.0
_MAX_COLD_COMPLETION_TIMEOUT_SEC = 3600.0


@dataclass(frozen=True, slots=True)
class ColdBudgetSettings:
    """解析后的三项预算（秒）。"""

    request_timeout_sec: float
    cold_initial_response_timeout_sec: float
    cold_completion_timeout_sec: float


def _bounded(cfg: dict, key: str, default: float, lo: float, hi: float) -> float:
    try:
        value = float(_cfg_get(cfg, key, default))
    except (TypeError, ValueError):
        return default
    return min(max(value, lo), hi)


def cold_budget_settings_from_config(cfg: dict) -> ColdBudgetSettings:
    """读 codegraph.{request_timeout_sec, cold_initial_response_timeout_sec,
    cold_completion_timeout_sec}；非法/缺省 fail-safe 到默认。"""
    return ColdBudgetSettings(
        request_timeout_sec=_bounded(
            cfg, "codegraph.request_timeout_sec",
            DEFAULT_REQUEST_TIMEOUT_SEC,
            _MIN_REQUEST_TIMEOUT_SEC, _MAX_REQUEST_TIMEOUT_SEC,
        ),
        cold_initial_response_timeout_sec=_bounded(
            cfg, "codegraph.cold_initial_response_timeout_sec",
            DEFAULT_COLD_INITIAL_RESPONSE_TIMEOUT_SEC,
            _MIN_COLD_INITIAL_RESPONSE_TIMEOUT_SEC, _MAX_COLD_INITIAL_RESPONSE_TIMEOUT_SEC,
        ),
        cold_completion_timeout_sec=_bounded(
            cfg, "codegraph.cold_completion_timeout_sec",
            DEFAULT_COLD_COMPLETION_TIMEOUT_SEC,
            _MIN_COLD_COMPLETION_TIMEOUT_SEC, _MAX_COLD_COMPLETION_TIMEOUT_SEC,
        ),
    )


__all__ = [
    "ColdBudgetSettings",
    "DEFAULT_COLD_COMPLETION_TIMEOUT_SEC",
    "DEFAULT_COLD_INITIAL_RESPONSE_TIMEOUT_SEC",
    "DEFAULT_REQUEST_TIMEOUT_SEC",
    "cold_budget_settings_from_config",
]
