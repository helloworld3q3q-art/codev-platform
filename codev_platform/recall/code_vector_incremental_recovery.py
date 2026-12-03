"""CodeVec 原地增量写入的 522 恢复边界。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
import logging
from pathlib import Path

from codev_platform.chroma.collection_integrity import is_sqlite_short_read_error
from codev_platform.recall.code_vector_build_target import (
    CodeVecBuildTarget,
    close_writer_before_proof,
)
from codev_platform.recall.code_vector_checkpoint import (
    checkpoint_resume_fingerprints_match,
    load_checkpoint_meta,
)
from codev_platform.recall.code_vector_paths import code_vec_collection_name


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CodeVecRecoverySource:
    """已撤销 current 的只读向量来源。"""

    collection: object
    close: Callable[[], None]


@dataclass(frozen=True)
class IncrementalRecoveryOperations:
    """恢复时需要的窄协作者，避免依赖完整构建编排。"""

    load_manifest: Callable[[Path], tuple[dict, bool]]
    write_json: Callable[[Path, object], None]
    write_checkpoint: Callable[..., None]
    transfer_checkpoint_embeddings: Callable[..., None]


@dataclass(frozen=True)
class IncrementalRecoveryContext:
    """已撤销 current 向 side-build 恢复所需的本轮只读输入。"""

    project_id: str
    current_dir: Path
    current_meta_path: Path
    recovery_manifest_path: Path
    fingerprint: Mapping[str, object]
    new_manifest: Mapping[str, object]
    text_by_id: Mapping[str, str]
    meta_by_id: Mapping[str, dict]
    batch_size: int


@dataclass(frozen=True)
class _ReusableRecoveryCheckpoint:
    """已通过 provenance 和内容哈希门禁的旧向量集合。"""

    node_ids: list[str]
    embedding_dimension: int


@dataclass
class _RecoveryCheckpointWriter:
    """将每个已提交迁移批次原子记入 side-build checkpoint。"""

    target: CodeVecBuildTarget
    manifest: Mapping[str, object]
    embedding_dimension: int
    operations: IncrementalRecoveryOperations
    copied: dict[str, object] = field(default_factory=dict)

    def checkpoint(self, node_ids: list[str]) -> None:
        next_copied = {
            **self.copied,
            **{node_id: self.manifest[node_id] for node_id in node_ids},
        }
        self.operations.write_json(self.target.manifest_path, next_copied)
        self.operations.write_checkpoint(
            self.target.meta_path,
            self.target.fingerprint,
            embedding_dimension=self.embedding_dimension,
            checkpoint_entries=len(next_copied),
            write_operations=len(next_copied),
        )
        self.copied.clear()
        self.copied.update(next_copied)


def open_revoked_incremental_recovery_source(
    directory: Path,
    project_id: str,
) -> CodeVecRecoverySource:
    """只读打开旧 current；不调用 ensure_wal 或 get_or_create。"""
    import chromadb

    client = chromadb.PersistentClient(path=str(directory))
    close = getattr(client, "close", None)
    if not callable(close):
        raise RuntimeError("code_vec 恢复来源客户端缺少关闭接口")
    try:
        collection = client.get_collection(code_vec_collection_name(project_id))
    except Exception:
        close()
        raise
    return CodeVecRecoverySource(collection=collection, close=close)


def discard_recovery_manifest(path: Path) -> None:
    """清理已被成功 manifest 覆盖或无法验证的恢复快照。"""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("[code_vec] 无法清理已过期恢复 manifest: %s", path, exc_info=True)


def _find_reusable_checkpoint(
    context: IncrementalRecoveryContext,
    operations: IncrementalRecoveryOperations,
) -> _ReusableRecoveryCheckpoint | None:
    """只接受与本轮 provenance 和源码内容均匹配的旧 checkpoint。"""
    if not context.recovery_manifest_path.is_file():
        return None
    source_manifest, valid = operations.load_manifest(context.recovery_manifest_path)
    meta = load_checkpoint_meta(context.current_meta_path)
    if (
        not valid
        or meta is None
        or len(source_manifest) != meta["checkpoint_entries"]
        or not checkpoint_resume_fingerprints_match(
            meta["fingerprint"], context.fingerprint,
        )
    ):
        discard_recovery_manifest(context.recovery_manifest_path)
        return None

    reusable_ids = [
        node_id
        for node_id, digest in source_manifest.items()
        if context.new_manifest.get(node_id) == digest
    ]
    if not reusable_ids:
        return None
    return _ReusableRecoveryCheckpoint(
        node_ids=reusable_ids,
        embedding_dimension=int(meta["embedding_dimension"]),
    )


def _close_recovery_source(source: CodeVecRecoverySource | None) -> None:
    """只读恢复来源的生命周期仅由恢复边界负责。"""
    if source is None:
        return
    try:
        source.close()
    except Exception:  # noqa: BLE001 - 进程退出仍会回收只读来源
        logger.warning("[code_vec] 已撤销 current 的恢复来源关闭失败", exc_info=True)


def _copy_reusable_checkpoint(
    target: CodeVecBuildTarget,
    context: IncrementalRecoveryContext,
    checkpoint: _ReusableRecoveryCheckpoint,
    operations: IncrementalRecoveryOperations,
    source_opener: Callable[[Path, str], CodeVecRecoverySource],
) -> dict[str, object]:
    """复制候选旧向量；来源失败时保留已证明的目标 checkpoint。"""
    writer = _RecoveryCheckpointWriter(
        target=target,
        manifest=context.new_manifest,
        embedding_dimension=checkpoint.embedding_dimension,
        operations=operations,
    )
    source: CodeVecRecoverySource | None = None
    try:
        source = source_opener(context.current_dir, context.project_id)
        operations.transfer_checkpoint_embeddings(
            source.collection,
            target.collection,
            checkpoint.node_ids,
            text_by_id=context.text_by_id,
            meta_by_id=context.meta_by_id,
            expected_dimension=checkpoint.embedding_dimension,
            on_committed=writer.checkpoint,
            batch_size=context.batch_size,
        )
    except Exception:  # noqa: BLE001 - 旧 current 仅是可选恢复来源
        logger.warning(
            "[code_vec] %s: 已撤销 current 可复制 %d 条，实际已恢复 %d 条；"
            "其余由 side-build 重新嵌入",
            context.project_id,
            len(checkpoint.node_ids),
            len(writer.copied),
            exc_info=True,
        )
    finally:
        _close_recovery_source(source)
    return writer.copied


def reuse_revoked_incremental_vectors(
    target: CodeVecBuildTarget,
    *,
    context: IncrementalRecoveryContext,
    operations: IncrementalRecoveryOperations,
    source_opener: Callable[[Path, str], CodeVecRecoverySource] = (
        open_revoked_incremental_recovery_source
    ),
) -> tuple[CodeVecBuildTarget, dict[str, object]]:
    """将未变向量复制到新 side-build；旧 current 仅作为可选来源。"""
    if target.build_id is None or target.resumed:
        return target, {}
    checkpoint = _find_reusable_checkpoint(context, operations)
    if checkpoint is None:
        return target, {}
    copied = _copy_reusable_checkpoint(
        target,
        context,
        checkpoint,
        operations,
        source_opener,
    )

    if copied:
        target = replace(
            target,
            embedding_dimension=checkpoint.embedding_dimension,
            write_operations=max(target.write_operations, len(copied)),
        )
    return target, copied


def retry_incremental_upsert_after_short_read(
    target: CodeVecBuildTarget,
    failure: Exception,
    *,
    base: Path,
    project_id: str,
    fingerprint: dict[str, object],
    open_target: Callable[..., CodeVecBuildTarget],
    attempt: Callable[[CodeVecBuildTarget], tuple[dict, int | None]],
) -> tuple[CodeVecBuildTarget, tuple[dict, int | None]]:
    """522 已耗尽时只换一次写客户端，避免直接降级整仓 side-build。"""
    if not is_sqlite_short_read_error(failure):
        raise failure
    logger.warning(
        "[code_vec] %s: SQLite 522 重试耗尽，刷新 current 写客户端后重试一次增量",
        project_id,
    )
    close_writer_before_proof(target)
    refreshed = open_target(
        base,
        project_id,
        full=False,
        fingerprint=fingerprint,
    )
    if refreshed.build_id is not None or refreshed.build_dir != target.build_dir:
        close_writer_before_proof(refreshed)
        raise RuntimeError("code_vec 522 恢复未重新打开 current 写目标")
    return refreshed, attempt(refreshed)


__all__ = [
    "CodeVecRecoverySource",
    "IncrementalRecoveryContext",
    "IncrementalRecoveryOperations",
    "discard_recovery_manifest",
    "open_revoked_incremental_recovery_source",
    "retry_incremental_upsert_after_short_read",
    "reuse_revoked_incremental_vectors",
]
