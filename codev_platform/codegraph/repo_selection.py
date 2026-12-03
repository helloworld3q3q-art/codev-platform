"""CodeGraph 多仓代理的显式单仓选择。"""
from __future__ import annotations

from pathlib import Path
from typing import Protocol, TypeVar


class RepoBackend(Protocol):
    repo: Path


BackendT = TypeVar("BackendT", bound=RepoBackend)


class RepoSelectionError(ValueError):
    """调用方给出的仓路径无法唯一映射到当前逻辑项目。"""


def _portable_path(value: object) -> str:
    """把 Windows/Posix 路径转成仅用于比较的跨平台形式。"""
    return str(value or "").strip().replace("\\", "/").rstrip("/").casefold()


def _portable_name(value: object) -> str:
    normalized = _portable_path(value)
    return normalized.rsplit("/", 1)[-1] if normalized else ""


def select_repo_slots(
    slots: list[tuple[str, BackendT]],
    project_path: object | None,
) -> list[tuple[str, BackendT]]:
    """显式 projectPath 命中单仓；未传时保留逻辑项目 fan-out。"""
    requested = _portable_path(project_path)
    if not requested:
        return slots

    exact = [slot for slot in slots if _portable_path(slot[1].repo) == requested]
    if len(exact) == 1:
        return exact

    requested_name = _portable_name(requested)
    by_name = [slot for slot in slots if _portable_name(slot[1].repo) == requested_name]
    if len(by_name) == 1:
        return by_name
    raise RepoSelectionError("projectPath does not uniquely identify a registered repository")


__all__ = ["RepoSelectionError", "select_repo_slots"]
