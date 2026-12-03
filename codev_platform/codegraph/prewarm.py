"""CodeGraph 后端启动预热组件（单一职责：把登记仓后端在被查询前带热）。

机理（与冷窗机制正交，不改任何既有超时/准入语义）：
server 按仓懒启动 `codegraph serve --mcp` 子进程；冷请求 5 秒初始窗口快速失败
（fail-fast 既定设计），90 秒后台转热窗口超窗即杀子进程——超大仓可能反复冷启动。
预热 = 对每个后端槽发一次"无冷窗"的耐心调用（codegraph_status），调用完成后
后端 warmed=True，此后查询零冷启动瞬时失败。

可插拔/可测：槽集合、配置、gate、logger 全部参数注入（本组件零全局依赖）；
并发有界（防同步风暴打满 CPU）；逐槽软失败（单仓异常不影响其他仓）。
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from codev_platform.core.config import get as _cfg_get

DEFAULT_PREWARM_TIMEOUT_SEC = 300.0
DEFAULT_PREWARM_CONCURRENCY = 2
_MIN_TIMEOUT_SEC = 10.0
_MAX_TIMEOUT_SEC = 3600.0
_MAX_CONCURRENCY = 4

BackendSlot = tuple[str, Any]  # (label, backend) —— backend 只需暴露 async request(...) 与 warmed


@dataclass(frozen=True, slots=True)
class PrewarmSettings:
    """预热开关与边界（来自 config codegraph.prewarm*）。"""

    enabled: bool = True
    timeout_sec: float = DEFAULT_PREWARM_TIMEOUT_SEC
    concurrency: int = DEFAULT_PREWARM_CONCURRENCY


def prewarm_settings_from_config(cfg: dict) -> PrewarmSettings:
    """从配置解析预热设置；越界值收敛到安全区间（fail-safe）。"""
    enabled = bool(_cfg_get(cfg, "codegraph.prewarm", True))
    try:
        timeout = float(_cfg_get(cfg, "codegraph.prewarm_timeout_sec", DEFAULT_PREWARM_TIMEOUT_SEC))
    except (TypeError, ValueError):
        timeout = DEFAULT_PREWARM_TIMEOUT_SEC
    try:
        concurrency = int(_cfg_get(cfg, "codegraph.prewarm_concurrency", DEFAULT_PREWARM_CONCURRENCY))
    except (TypeError, ValueError):
        concurrency = DEFAULT_PREWARM_CONCURRENCY
    return PrewarmSettings(
        enabled=enabled,
        timeout_sec=min(max(timeout, _MIN_TIMEOUT_SEC), _MAX_TIMEOUT_SEC),
        concurrency=min(max(concurrency, 1), _MAX_CONCURRENCY),
    )


def collect_project_ids(project_ids: Iterable[str], meta_names: Iterable[str]) -> list[str]:
    """项目枚举合并（config.projects 键 + platform_meta 项目名），去重排序。"""
    names = {str(p).strip() for p in project_ids} | {str(m).strip() for m in meta_names}
    return sorted(n for n in names if n)


async def prewarm_backends(
    slots: Iterable[BackendSlot],
    *,
    settings: PrewarmSettings,
    tool_name: str = "codegraph_status",
    gate: Callable[[], None] | None = None,
    logger: Callable[[str], None] | None = None,
) -> dict[str, str]:
    """逐槽并发预热；返回 {label: outcome}，outcome ∈ warmed / already-warm / timeout / error / skipped。"""
    def log(msg: str) -> None:
        if logger is not None:
            logger(f"[prewarm] {msg}")

    slot_list = list(slots)
    if not settings.enabled or not slot_list:
        return {label: "skipped" for label, _ in slot_list}

    if gate is not None:
        try:
            gate()
        except Exception as exc:  # noqa: BLE001 - 维护门禁拒绝 = 整体跳过，软着陆
            log(f"跳过预热（门禁拒绝）: {type(exc).__name__}")
            return {label: "skipped" for label, _ in slot_list}

    semaphore = asyncio.Semaphore(max(1, settings.concurrency))

    async def warm_one(label: str, backend: Any) -> tuple[str, str]:
        async with semaphore:
            if getattr(backend, "warmed", False):
                return label, "already-warm"
            log(f"预热 {label} ...")
            try:
                await asyncio.wait_for(
                    backend.request("call", tool_name, {}),
                    timeout=settings.timeout_sec,
                )
            except asyncio.TimeoutError:
                log(f"预热 {label} 超时（后台转热仍会继续）")
                return label, "timeout"
            except Exception as exc:  # noqa: BLE001 - 逐槽软失败
                log(f"预热 {label} 失败: {type(exc).__name__}")
                return label, "error"
            outcome = "warmed" if getattr(backend, "warmed", False) else "done"
            log(f"预热 {label} -> {outcome}")
            return label, outcome

    results = await asyncio.gather(*(warm_one(label, be) for label, be in slot_list))
    return dict(results)
