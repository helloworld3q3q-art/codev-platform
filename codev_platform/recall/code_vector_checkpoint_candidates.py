"""未发布 code_vec side-build 的候选选择与 checkpoint 状态。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from codev_platform.core.index_handoff import read_pointer
from codev_platform.recall.code_vector_checkpoint import (
    checkpoint_resume_digest,
    checkpoint_resume_fingerprints_match,
    load_checkpoint_meta,
    load_checkpoint_meta_for_storage_migration,
)
from codev_platform.recall.code_vector_manifest import load_incremental_manifest
from codev_platform.recall.code_vector_paths import MANIFEST_META_NAME, MANIFEST_NAME


def _candidate_order(path: Path) -> tuple[int, str]:
    """返回 checkpoint 文件时间与路径名，用于同进度候选的确定性平局。"""
    try:
        updated = max(
            (path / MANIFEST_META_NAME).stat().st_mtime_ns,
            (path / MANIFEST_NAME).stat().st_mtime_ns,
        )
    except OSError:
        updated = -1
    return updated, path.name


def _side_build_candidates(base: Path) -> list[Path]:
    root = base / "builds"
    if not root.is_dir():
        return []
    current_id = read_pointer(base)
    candidates = [
        path for path in root.iterdir() if path.is_dir() and path.name != current_id
    ]
    return sorted(candidates, key=_candidate_order, reverse=True)


def _checkpoint_state(
    path: Path,
    health_check: Callable[[Path], bool],
    *,
    loader: Callable[[Path], dict[str, object] | None] = load_checkpoint_meta,
) -> tuple[dict, int] | None:
    meta = loader(path / MANIFEST_META_NAME)
    if meta is None:
        return None
    manifest, valid = load_incremental_manifest(path / MANIFEST_NAME)
    entries = int(meta["checkpoint_entries"])
    if not valid or len(manifest) != entries or not health_check(path):
        return None
    return meta, entries


def _best_compatible_checkpoint(
    base: Path,
    *,
    health_check: Callable[[Path], bool],
    loader: Callable[[Path], dict[str, object] | None],
    compatible: Callable[[dict[str, object]], bool],
) -> Path | None:
    """在同一内容策略下优先恢复已证明进度最高的 side-build。"""
    winner: tuple[int, tuple[int, str], Path] | None = None
    for path in _side_build_candidates(base):
        state = _checkpoint_state(path, health_check, loader=loader)
        if state is None:
            continue
        meta, entries = state
        if not compatible(meta):
            continue
        candidate = (entries, _candidate_order(path), path)
        if winner is None or candidate[:2] > winner[:2]:
            winner = candidate
    return None if winner is None else winner[2]


def find_resumable_checkpoint(
    base: Path,
    expected_fingerprint: dict[str, object] | None,
    *,
    health_check: Callable[[Path], bool],
) -> Path | None:
    """返回内容策略兼容且已验证进度最高的未发布 side-build。"""
    return _best_compatible_checkpoint(
        base,
        health_check=health_check,
        loader=load_checkpoint_meta,
        compatible=lambda meta: (
            expected_fingerprint is None
            or checkpoint_resume_fingerprints_match(
                meta["fingerprint"], expected_fingerprint,
            )
        ),
    )


def find_storage_migration_checkpoint(
    base: Path,
    expected_fingerprint: dict[str, object],
    *,
    storage_policy_version: int,
    health_check: Callable[[Path], bool],
) -> Path | None:
    """返回可安全迁移到当前 profile 的最高进度上一代 side-build。"""
    return _best_compatible_checkpoint(
        base,
        health_check=health_check,
        loader=lambda meta_path: load_checkpoint_meta_for_storage_migration(
            meta_path,
            storage_policy_version=storage_policy_version,
        ),
        compatible=lambda meta: checkpoint_resume_fingerprints_match(
            meta["fingerprint"], expected_fingerprint,
        ),
    )


def checkpoint_progress(
    base: Path,
    *,
    health_check: Callable[[Path], bool],
) -> dict[str, int]:
    """每个续跑兼容策略只返回健康候选的最大已证明进度。"""
    latest: dict[str, int] = {}
    for path in _side_build_candidates(base):
        state = _checkpoint_state(path, health_check)
        if state is None:
            continue
        meta, entries = state
        digest = checkpoint_resume_digest(meta["fingerprint"])
        latest[digest] = max(latest.get(digest, 0), entries)
    return latest


__all__ = [
    "checkpoint_progress",
    "find_resumable_checkpoint",
    "find_storage_migration_checkpoint",
]
