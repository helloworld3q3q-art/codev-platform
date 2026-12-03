"""code_vec HNSW 容量不足时的 side-build 迁移。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
import shutil

from codev_platform.recall.code_vector_build_target import (
    CodeVecBuildTarget,
    close_writer_before_proof,
)


@dataclass(frozen=True)
class CapacityTargetState:
    """容量检查前后共同传递的构建目标状态。"""

    target: CodeVecBuildTarget
    persisted_manifest: dict
    changed: list[str]
    deleted: list[str]


@dataclass(frozen=True)
class CapacityMigrationContext:
    """迁移 checkpoint 所需的本轮只读构建输入。"""

    base: Path
    project_id: str
    new_manifest: Mapping[str, object]
    text_by_id: Mapping[str, str]
    meta_by_id: Mapping[str, dict]
    batch_size: int


@dataclass(frozen=True)
class CapacityMigrationOperations:
    """容量迁移边界的可替换协作者。"""

    open_target: Callable[..., CodeVecBuildTarget]
    has_write_capacity: Callable[[object], bool]
    transfer_checkpoint_embeddings: Callable[..., None]
    write_json: Callable[[Path, object], None]
    write_checkpoint: Callable[..., None]


def planned_write_operations(state: CapacityTargetState) -> int:
    """返回本轮完成后的累计写入账本，用于 checkpoint 元数据。"""
    write_operations = max(state.target.write_operations, len(state.persisted_manifest))
    return write_operations + len(state.changed) + len(state.deleted)


def ensure_capacity_target(
    context: CapacityMigrationContext,
    state: CapacityTargetState,
    operations: CapacityMigrationOperations,
) -> CapacityTargetState:
    """确保目标在创建期已匹配当前 HNSW 写入 profile，必要时迁移 checkpoint。"""
    if not state.changed and not state.deleted:
        return state
    if type(context.batch_size) is not int or context.batch_size <= 0:
        raise ValueError("code_vec 容量迁移批次无效")

    if operations.has_write_capacity(state.target.collection):
        return state

    if _is_empty_new_side_build(state):
        migrated = _replace_empty_target(context, state, operations)
    else:
        migrated = _migrate_checkpoint(context, state, operations)

    if not operations.has_write_capacity(migrated.target.collection):
        raise RuntimeError("code_vec 新 side-build 未证明 HNSW 写入策略")
    return migrated


def _is_empty_new_side_build(state: CapacityTargetState) -> bool:
    target = state.target
    return target.build_id is not None and not target.resumed and not state.persisted_manifest


def _open_capacity_target(
    context: CapacityMigrationContext,
    fingerprint: dict[str, object],
    operations: CapacityMigrationOperations,
) -> CodeVecBuildTarget:
    target = operations.open_target(
        context.base,
        context.project_id,
        full=True,
        fingerprint=fingerprint,
        allow_resume=False,
        preserve_existing_builds=True,
    )
    if target.build_id is None or target.resumed:
        raise RuntimeError("code_vec 容量迁移未创建新的 side-build")
    return target


def _replace_empty_target(
    context: CapacityMigrationContext,
    state: CapacityTargetState,
    operations: CapacityMigrationOperations,
) -> CapacityTargetState:
    """只删除本轮刚创建且尚无 checkpoint 的空目标。"""
    target = state.target
    close_writer_before_proof(target)
    shutil.rmtree(target.build_dir, ignore_errors=True)
    replacement = _open_capacity_target(
        context,
        target.fingerprint,
        operations,
    )
    return replace(state, target=replacement)


def _migrate_checkpoint(
    context: CapacityMigrationContext,
    state: CapacityTargetState,
    operations: CapacityMigrationOperations,
) -> CapacityTargetState:
    """复制仍与当前源码一致的 checkpoint 向量到安全的新 side-build。"""
    source = state.target
    reusable_ids = _reusable_checkpoint_ids(context, state)
    if not reusable_ids:
        target = _open_capacity_target(
            context,
            source.fingerprint,
            operations,
        )
        close_writer_before_proof(source)
        return CapacityTargetState(target, {}, state.changed, [])

    dimension = source.embedding_dimension
    if dimension is None:
        close_writer_before_proof(source)
        raise RuntimeError("code_vec 容量迁移缺少 checkpoint 嵌入维度")

    target = _open_capacity_target(
        context,
        source.fingerprint,
        operations,
    )
    copied: dict = {}

    def checkpoint_copied(node_ids: list[str]) -> None:
        copied.update((node_id, context.new_manifest[node_id]) for node_id in node_ids)
        operations.write_json(target.manifest_path, copied)
        operations.write_checkpoint(
            target.meta_path,
            target.fingerprint,
            embedding_dimension=dimension,
            checkpoint_entries=len(copied),
            write_operations=len(copied),
        )

    try:
        operations.transfer_checkpoint_embeddings(
            source.collection,
            target.collection,
            reusable_ids,
            text_by_id=context.text_by_id,
            meta_by_id=context.meta_by_id,
            expected_dimension=dimension,
            on_committed=checkpoint_copied,
            batch_size=context.batch_size,
        )
    except Exception:
        close_writer_before_proof(target)
        raise
    finally:
        close_writer_before_proof(source)

    target = replace(
        target,
        embedding_dimension=dimension,
        write_operations=len(copied),
    )
    return CapacityTargetState(target, copied, state.changed, [])


def _reusable_checkpoint_ids(
    context: CapacityMigrationContext,
    state: CapacityTargetState,
) -> list[str]:
    changed = set(state.changed)
    return [
        node_id
        for node_id in state.persisted_manifest
        if node_id in context.new_manifest and node_id not in changed
    ]


__all__ = [
    "CapacityMigrationContext",
    "CapacityMigrationOperations",
    "CapacityTargetState",
    "ensure_capacity_target",
    "planned_write_operations",
]
