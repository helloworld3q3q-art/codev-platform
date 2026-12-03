"""platform-docs 多租户冷启动的纯 readiness 与预热策略。"""

from __future__ import annotations

import threading

from collections.abc import Callable


def service_ready(
    *,
    model_ready: bool,
    default_project_id: str | None,
    default_collection_ready: bool,
) -> bool:
    """无默认租户时允许 collection 按请求加载；模型始终必须先就绪。"""
    return model_ready and (default_project_id is None or default_collection_ready)


def prewarm_default_project(
    default_project_id: str | None,
    *,
    ensure_model: Callable[[], object],
    ensure_project: Callable[[str], object],
) -> None:
    """预热模型，并且只在存在默认租户时预加载其 collection。"""
    if default_project_id is None:
        ensure_model()
        return
    ensure_project(default_project_id)


_PREWARM_DONE = threading.Event()
_PREWARM_DONE.set()  # 无预热路径默认就绪；HTTP 早绑定路径在启动预热线程前 clear


def prewarm_done() -> bool:
    """启动预热是否已完成（未完成时请求端跳过 eager 加载，工具调用经 ensure 锁等待）。"""
    return _PREWARM_DONE.is_set()


def begin_prewarm_window() -> None:
    """标记进入预热窗口（HTTP 早绑定路径在启动预热线程前调用）。"""
    _PREWARM_DONE.clear()


def mark_prewarm_done() -> None:
    """预热完成（或失败收尾）后放行 eager 加载。"""
    _PREWARM_DONE.set()


__all__ = [
    "begin_prewarm_window",
    "mark_prewarm_done",
    "prewarm_default_project",
    "prewarm_done",
    "service_ready",
]
