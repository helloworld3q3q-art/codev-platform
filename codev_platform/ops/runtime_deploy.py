"""退役生产部署计划的严格加载与无秘密 CLI 门禁。"""

from __future__ import annotations

import json
import os
import stat
import sys
from collections.abc import Mapping
from pathlib import Path

from codev_platform.runtime_deployment_contract import (
    DeploymentPlan,
    RuntimeDeploymentError,
    decode_deployment_plan,
)


_MAX_PLAN_BYTES = 64 * 1024


def load_deployment_plan(path: Path) -> DeploymentPlan:
    """从单次文件快照严格解码计划，拒绝重复键、额外键和路径竞态。"""
    return decode_deployment_plan(_read_plan_snapshot(path))


def cmd_runtime_deploy(args: object) -> int:
    """旧全量部署命令只返回稳定退役错误，不读取计划或触发副作用。"""
    del args
    _emit(
        {
            "error": "runtime_deploy_retired",
            "kind": "deployment",
            "replacement": "runtime promote",
            "status": "error",
        },
        error=True,
    )
    return 2


def _read_plan_snapshot(path: object) -> bytes:
    if not isinstance(path, Path) or not path.is_absolute():
        raise RuntimeDeploymentError("生产部署计划路径无效")
    descriptor: int | None = None
    try:
        linked = path.lstat()
        if not _trusted_plan_metadata(linked):
            raise RuntimeDeploymentError("生产部署计划文件不受信任")
        flags = (
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        descriptor = os.open(path, flags)
        opened = os.fstat(descriptor)
        if _metadata_identity(linked) != _metadata_identity(opened):
            raise RuntimeDeploymentError("生产部署计划读取前发生变化")
        blocks: list[bytes] = []
        total = 0
        while True:
            block = os.read(descriptor, min(8192, _MAX_PLAN_BYTES + 1 - total))
            if not block:
                break
            blocks.append(block)
            total += len(block)
            if total > _MAX_PLAN_BYTES:
                raise RuntimeDeploymentError("生产部署计划超出固定上限")
        after = os.fstat(descriptor)
        if _metadata_identity(opened) != _metadata_identity(after) or total != after.st_size:
            raise RuntimeDeploymentError("生产部署计划读取期间发生变化")
        return b"".join(blocks)
    except (KeyboardInterrupt, SystemExit, MemoryError):
        raise
    except RuntimeDeploymentError:
        raise
    except (OSError, ValueError, TypeError):
        raise RuntimeDeploymentError("生产部署计划无法安全读取") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _trusted_plan_metadata(metadata: os.stat_result) -> bool:
    return (
        stat.S_ISREG(metadata.st_mode)
        and not stat.S_ISLNK(metadata.st_mode)
        and metadata.st_nlink == 1
        and 0 < metadata.st_size <= _MAX_PLAN_BYTES
    )


def _metadata_identity(metadata: os.stat_result) -> tuple[int, ...]:
    identity = (
        metadata.st_dev,
        metadata.st_ino,
        metadata.st_mode,
        metadata.st_uid,
        metadata.st_gid,
        metadata.st_nlink,
        metadata.st_size,
        metadata.st_mtime_ns,
    )
    # Windows 的 path stat / fd stat 会对 ctime 做不同精度换算；生产 Linux 保留 ctime 门禁。
    return (*identity, metadata.st_ctime_ns) if os.name == "posix" else identity


def _emit(payload: Mapping[str, object], *, error: bool = False) -> None:
    print(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        file=sys.stderr if error else sys.stdout,
        flush=True,
    )


__all__ = ["cmd_runtime_deploy", "load_deployment_plan"]
