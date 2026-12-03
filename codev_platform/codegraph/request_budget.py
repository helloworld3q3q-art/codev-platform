"""CodeGraph 后端启动与请求的有界时间预算。"""
from __future__ import annotations

import math


def backend_call_timeout(
    *,
    backend_ready: bool,
    request_timeout_sec: float,
    startup_timeout_sec: float,
) -> float:
    """后端未就绪时，为已有启动协调器保留独立且有限的启动预算。"""
    request_timeout = _positive_timeout(request_timeout_sec, "request_timeout_sec")
    startup_timeout = _positive_timeout(startup_timeout_sec, "startup_timeout_sec")
    if type(backend_ready) is not bool:
        raise ValueError("backend_ready 必须是布尔值")
    return request_timeout if backend_ready else request_timeout + startup_timeout


def _positive_timeout(value: object, field: str) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{field} 必须是正数")
    resolved = float(value)
    if not math.isfinite(resolved) or resolved <= 0:
        raise ValueError(f"{field} 必须是有限正数")
    return resolved


__all__ = ["backend_call_timeout"]
