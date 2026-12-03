"""CodeGraph 代理对外错误与内部详情脱敏策略。"""

from __future__ import annotations

from codev_platform.core.obslog import redact_text

PUBLIC_BACKEND_FAILURE = "CodeGraph 后端执行失败"
PUBLIC_BACKEND_TIMEOUT = "CodeGraph 后端响应超时或目标仓正在首次同步，请稍后重试"
PUBLIC_TOOL_FAILURE = "CodeGraph 工具执行失败"
BACKEND_CALL_FAILED = "backend_call_failed"
BACKEND_CALL_TIMED_OUT = "backend_call_timed_out"
BACKEND_RETURNED_ERROR = "backend_returned_error"


def protected_error_detail(error: object) -> str:
    """内部日志只保留长度与摘要，不输出异常原文、路径或凭据。"""
    return str(redact_text(str(error), "prod"))


__all__ = [
    "BACKEND_CALL_FAILED",
    "BACKEND_CALL_TIMED_OUT",
    "BACKEND_RETURNED_ERROR",
    "PUBLIC_BACKEND_FAILURE",
    "PUBLIC_BACKEND_TIMEOUT",
    "PUBLIC_TOOL_FAILURE",
    "protected_error_detail",
]
