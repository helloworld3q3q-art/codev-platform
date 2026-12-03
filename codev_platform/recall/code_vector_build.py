"""代码向量索引的目标管理、checkpoint 与构建编排。"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
from pathlib import Path
import uuid

from codev_platform.chroma.collection_integrity import (
    CollectionIntegrityError,
    delete_ids_with_transient_compaction_retry,
    upsert_with_transient_compaction_retry,
)
from codev_platform.core.index_handoff import (
    begin_build,
    commit_build,
    gc_builds,
    new_build_id,
    resolve_current,
)
from codev_platform.recall.code_vector_checkpoint import (
    build_checkpoint_fingerprint,
    load_checkpoint_meta,
    load_checkpoint_meta_for_storage_migration,
    storage_policy_matches,
    write_checkpoint_meta,
)
from codev_platform.recall.code_vector_checkpoint_candidates import (
    checkpoint_progress as _checkpoint_progress,
    find_resumable_checkpoint,
    find_storage_migration_checkpoint,
)
from codev_platform.recall.code_vector_chroma_config import (
    CODE_VEC_CHROMA_STORAGE_POLICY_VERSION,
    code_vec_collection_has_write_capacity,
    open_code_vec_collection,
)
from codev_platform.recall.code_vector_capacity_migration import (
    CapacityMigrationContext,
    CapacityMigrationOperations,
    CapacityTargetState,
    ensure_capacity_target,
    planned_write_operations,
)
from codev_platform.recall.code_vector_checkpoint_transfer import (
    transfer_checkpoint_embeddings,
)
from codev_platform.recall.code_vector_build_state import (
    DEFAULT_SKIP_KINDS,
    existing_chroma_healthy as _existing_chroma_healthy,
    read_enrich_mode as _read_enrich_mode,
    resolve_skip_kinds as _resolve_skip_kinds,
)
from codev_platform.recall.code_vector_build_target import (
    CodeVecBuildTarget as _CodeVecBuildTarget,
    close_writer_before_proof as _close_writer_before_proof,
)
from codev_platform.recall.code_vector_collection import collect_node_chunks
from codev_platform.recall.code_vector_io import write_json_atomic
from codev_platform.recall.code_vector_incremental_recovery import (
    IncrementalRecoveryContext,
    IncrementalRecoveryOperations,
    discard_recovery_manifest,
    retry_incremental_upsert_after_short_read,
    reuse_revoked_incremental_vectors,
)
from codev_platform.recall.code_vector_manifest import (
    load_incremental_manifest,
    valid_code_vector_manifest,
)
from codev_platform.recall.code_vector_paths import (
    MANIFEST_META_NAME,
    MANIFEST_NAME,
    RECOVERY_MANIFEST_NAME,
    code_vec_collection_name,
    code_vec_persist_dir,
)
from codev_platform.recall.code_vector_proof import (
    _reconcile_checkpoint_manifest,
    _verify_collection_ids,
)
from codev_platform.recall.code_vector_text import (
    _BASE_FIELD_MAX,
    _CHUNK_BODY_CHARS,
    _CHUNK_OVERLAP_LINES,
    _CLASS_HEAD_CHARS,
    _MAX_CHUNKS_PER_NODE,
    _TEXT_FIELDS,
    _diff_manifest,
    _node_chunks,
    _node_hash,
    _source_line_cache_scope,
)


logger = logging.getLogger(__name__)
_CODE_VEC_KEEP = 1
_UPSERT_BATCH = 64
_DEFAULT_SKIP_KINDS = DEFAULT_SKIP_KINDS


class CodeVecLockBusy(RuntimeError):
    """同一项目的代码向量写锁正被其它构建持有。"""


class _CheckpointDimensionMismatch(RuntimeError):
    """续建库维度与当前嵌入器不一致。"""


@dataclass(frozen=True)
class BuildHooks:
    """门面注入的可替换构建协作者，避免编排反向依赖兼容层。"""

    checkpoint_fingerprint: Callable[..., dict[str, object]]
    existing_chroma_healthy: Callable[[Path], bool]
    load_manifest: Callable[[Path], tuple[dict, bool]]
    read_enrich_mode: Callable[[Path], bool | None]
    open_target: Callable[..., _CodeVecBuildTarget]
    resumable_manifest: Callable[[_CodeVecBuildTarget], dict]
    discard_target: Callable[[_CodeVecBuildTarget, Path, str], _CodeVecBuildTarget]
    collect_chunks: Callable[..., tuple[dict, dict, dict]]
    delete_stale: Callable[[object, list[str], Path], None]
    upsert: Callable[..., tuple[dict, int | None]]
    verify: Callable[[_CodeVecBuildTarget, dict, Path], int]
    diff_manifest: Callable[[dict, dict], tuple[list[str], list[str]]]
    write_json: Callable[[Path, object], None]
    write_checkpoint: Callable[..., None]
    publish: Callable[[Path, str], None]
    has_write_capacity: Callable[[object, int], bool]
    transfer_checkpoint_embeddings: Callable[..., None]


def _collect_node_chunks(
    repo_specs,
    skip_kinds: frozenset,
    *,
    project_id: str | None = None,
    chunker: Callable = _node_chunks,
) -> tuple[dict, dict, dict]:
    """把文本切块策略注入多仓节点采集器。"""
    with _source_line_cache_scope():
        return collect_node_chunks(
            repo_specs,
            skip_kinds,
            project_id=project_id,
            chunker=chunker,
            hasher=_node_hash,
            logger=logger,
        )


def _collect_verified_node_chunks(
    repo_specs,
    skip_kinds: frozenset,
    manifest_path: Path | None,
    *,
    project_id: str,
    collector: Callable[..., tuple[dict, dict, dict]] = _collect_node_chunks,
    validator: Callable[[object], bool] = valid_code_vector_manifest,
) -> tuple[dict, dict, dict]:
    """采集节点并校验 manifest；失败时撤销可能被原地修改的成功标记。"""
    try:
        result = collector(repo_specs, skip_kinds, project_id=project_id)
        if not validator(result[0]):
            raise RuntimeError("code_vec manifest 超出资源或 schema 上限")
        return result
    except Exception:
        if manifest_path is not None:
            manifest_path.unlink(missing_ok=True)
        raise


def _code_vec_chunk_policy(storage_policy_version: int) -> dict[str, object]:
    """构造会进入 checkpoint 指纹的文本与存储策略。"""
    return {
        "schema_version": 1,
        "chroma_storage_policy_version": storage_policy_version,
        "text_fields": list(_TEXT_FIELDS),
        "base_field_max": _BASE_FIELD_MAX,
        "body_chars": _CHUNK_BODY_CHARS,
        "overlap_lines": _CHUNK_OVERLAP_LINES,
        "class_head_chars": _CLASS_HEAD_CHARS,
        "max_chunks_per_node": _MAX_CHUNKS_PER_NODE,
    }


def _find_resumable_full_build(
    base: Path,
    expected_fingerprint: dict[str, object] | None = None,
    *,
    health_check: Callable[[Path], bool] = _existing_chroma_healthy,
) -> Path | None:
    """返回与当前策略匹配且健康的最新未发布 side-build。"""
    return find_resumable_checkpoint(
        base, expected_fingerprint, health_check=health_check,
    )


def _find_storage_migration_full_build(
    base: Path,
    expected_fingerprint: dict[str, object],
    *,
    storage_policy_version: int,
    health_check: Callable[[Path], bool] = _existing_chroma_healthy,
) -> Path | None:
    """查找只可作为 storage profile 迁移源的旧 side-build。"""
    return find_storage_migration_checkpoint(
        base,
        expected_fingerprint,
        storage_policy_version=storage_policy_version,
        health_check=health_check,
    )


def has_resumable_full_build(
    project_id: str,
    *,
    persist_dir_resolver: Callable[[str], Path] = code_vec_persist_dir,
    finder: Callable[..., Path | None] = _find_resumable_full_build,
) -> bool:
    """判断项目是否存在可恢复的全量 side-build。"""
    return finder(persist_dir_resolver(project_id)) is not None


def code_vec_checkpoint_progress(
    project_id: str,
    *,
    persist_dir_resolver: Callable[[str], Path] = code_vec_persist_dir,
    health_check: Callable[[Path], bool] = _existing_chroma_healthy,
) -> dict[str, int]:
    """按续跑兼容构建策略返回最新可恢复 side-build 的 checkpoint。"""
    return _checkpoint_progress(
        persist_dir_resolver(project_id), health_check=health_check,
    )


def _open_code_vec_build_target(
    base: Path,
    project_id: str,
    *,
    full: bool,
    fingerprint: dict[str, object],
    allow_resume: bool = True,
    preserve_existing_builds: bool = False,
    migration_fingerprint: dict[str, object] | None = None,
    migration_storage_policy_version: int | None = None,
    finder: Callable[..., Path | None] = _find_resumable_full_build,
    migration_finder: Callable[..., Path | None] = _find_storage_migration_full_build,
) -> _CodeVecBuildTarget:
    """全量构建打开 side-build，增量构建打开当前目录。"""
    import chromadb
    from codev_platform.chroma import ensure_wal

    resumed = False
    resumed_from_storage_migration = False
    embedding_dimension = None
    write_operations = 0
    if full:
        resumable = finder(base, fingerprint) if allow_resume else None
        if (
            resumable is None
            and allow_resume
            and migration_fingerprint is not None
            and migration_storage_policy_version is not None
        ):
            resumable = migration_finder(
                base,
                migration_fingerprint,
                storage_policy_version=migration_storage_policy_version,
            )
            resumed_from_storage_migration = resumable is not None
        if resumable is not None:
            build_dir = resumable
            build_id = resumable.name
            resumed = True
            meta = (
                load_checkpoint_meta_for_storage_migration(
                    resumable / MANIFEST_META_NAME,
                    storage_policy_version=migration_storage_policy_version,
                )
                if resumed_from_storage_migration
                else load_checkpoint_meta(resumable / MANIFEST_META_NAME)
            )
            if meta is None:
                raise RuntimeError("code_vec 迁移候选 checkpoint 已失效")
            embedding_dimension = int(meta["embedding_dimension"]) if meta else None
            write_operations = int(meta["write_operations"]) if meta else 0
        else:
            if not preserve_existing_builds:
                gc_builds(base, keep=_CODE_VEC_KEEP)
            build_id = new_build_id(None, uuid.uuid4().hex)
            build_dir = begin_build(base, build_id)
    else:
        build_id = None
        build_dir = resolve_current(base)
        meta = load_checkpoint_meta(build_dir / MANIFEST_META_NAME)
        embedding_dimension = int(meta["embedding_dimension"]) if meta else None
        write_operations = int(meta["write_operations"]) if meta else 0
    build_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = build_dir / MANIFEST_NAME
    meta_path = build_dir / MANIFEST_META_NAME
    client = chromadb.PersistentClient(path=str(build_dir))
    ensure_wal(build_dir)
    collection = open_code_vec_collection(client, project_id)
    close_writer = getattr(client, "close", None)
    if not callable(close_writer):
        raise RuntimeError("code_vec 持久化客户端缺少关闭接口，拒绝跨进程完整性证明")
    return _CodeVecBuildTarget(
        build_dir=build_dir,
        manifest_path=manifest_path,
        meta_path=meta_path,
        collection=collection,
        build_id=build_id,
        resumed=resumed,
        fingerprint=fingerprint,
        embedding_dimension=embedding_dimension,
        close_writer=close_writer,
        write_operations=write_operations,
    )


def _resumable_manifest(
    target: _CodeVecBuildTarget,
    *,
    reconciler: Callable[..., dict] = _reconcile_checkpoint_manifest,
    writer: Callable[[Path, object], None] = write_json_atomic,
    checkpoint_writer: Callable[..., None] = write_checkpoint_meta,
) -> dict:
    """按重启后实际持久化 ID 收敛并返回 side-build checkpoint。"""
    if not target.resumed:
        return {}
    manifest, valid = load_incremental_manifest(target.manifest_path)
    if not valid:
        raise RuntimeError("code_vec 续跑 checkpoint 无效")
    recovered = reconciler(
        target.collection,
        manifest,
        max_uncheckpointed_ids=_UPSERT_BATCH,
    )
    if recovered != manifest:
        if target.embedding_dimension is None:
            raise RuntimeError("code_vec 续跑 checkpoint 缺少嵌入维度")
        writer(target.manifest_path, recovered)
        checkpoint_writer(
            target.meta_path,
            target.fingerprint,
            embedding_dimension=target.embedding_dimension,
            checkpoint_entries=len(recovered),
            write_operations=max(target.write_operations, len(manifest)),
        )
        logger.warning(
            "[code_vec] checkpoint 按实际持久化 ID 回退: %d -> %d",
            len(manifest),
            len(recovered),
        )
    return recovered


def _discard_and_open_clean_full_target(
    target: _CodeVecBuildTarget,
    base: Path,
    project_id: str,
    *,
    opener: Callable[..., _CodeVecBuildTarget] = _open_code_vec_build_target,
) -> _CodeVecBuildTarget:
    """删除未发布 side-build 并创建全新目标。"""
    import shutil

    if target.build_id is None:
        raise RuntimeError("code_vec full side-build 身份缺失")
    _close_writer_before_proof(target)
    shutil.rmtree(target.build_dir, ignore_errors=True)
    return opener(
        base,
        project_id,
        full=True,
        fingerprint=target.fingerprint,
        allow_resume=False,
    )


def _embedding_batch_dimension(embeddings: list[list[float]], expected: int) -> int:
    """验证一批嵌入的数量与维度并返回统一维度。"""
    if len(embeddings) != expected or not embeddings:
        raise RuntimeError("code_vec 嵌入返回数量无效")
    if any(not isinstance(vector, list) or not vector for vector in embeddings):
        raise RuntimeError("code_vec 嵌入向量无效")
    dimensions = {len(vector) for vector in embeddings}
    if len(dimensions) != 1:
        raise RuntimeError("code_vec 嵌入维度不一致")
    return next(iter(dimensions))


def _upsert_with_checkpoints(
    target: _CodeVecBuildTarget,
    embedder,
    *,
    changed: list[str],
    persisted: dict,
    manifest_by_id: dict,
    text_by_id: dict,
    meta_by_id: dict,
    writer: Callable[[Path, object], None] = write_json_atomic,
    checkpoint_writer: Callable[..., None] = write_checkpoint_meta,
    batch_size: int = _UPSERT_BATCH,
    write_operations: int = 0,
) -> tuple[dict, int | None]:
    """分批嵌入、写库并持久化可恢复 checkpoint。"""
    embedding_dimension = target.embedding_dimension
    for index in range(0, len(changed), batch_size):
        chunk = changed[index : index + batch_size]
        embeddings = embedder.encode_batch([text_by_id[node_id] for node_id in chunk])
        batch_dimension = _embedding_batch_dimension(embeddings, len(chunk))
        if embedding_dimension is None:
            embedding_dimension = batch_dimension
        elif batch_dimension != embedding_dimension:
            raise _CheckpointDimensionMismatch("code_vec checkpoint 与当前嵌入维度不一致")
        upsert_with_transient_compaction_retry(
            target.collection, chunk, embeddings,
            [text_by_id[node_id] for node_id in chunk],
            [meta_by_id[node_id] for node_id in chunk],
        )
        for node_id in chunk:
            persisted[node_id] = manifest_by_id[node_id]
        if target.build_id is not None:
            writer(target.manifest_path, persisted)
            checkpoint_writer(target.meta_path, target.fingerprint,
                              embedding_dimension=embedding_dimension,
                              checkpoint_entries=len(persisted),
                              write_operations=write_operations + index + len(chunk))
        suffix = " (manifest checkpointed)" if target.build_id is not None else ""
        logger.info("[code_vec] upserted %d/%d%s", min(index + batch_size, len(changed)),
                    len(changed), suffix)
    return persisted, embedding_dimension


def _delete_stale_nodes(collection, node_ids: list[str], manifest_path: Path) -> None:
    """删除失效向量；存储失败时撤销成功 manifest。"""
    if not node_ids:
        return
    try:
        delete_ids_with_transient_compaction_retry(collection, node_ids)
    except Exception as exc:  # noqa: BLE001 -- 删除失败必须使本次构建失败
        manifest_path.unlink(missing_ok=True)
        raise RuntimeError("code_vec 删除旧节点失败") from exc


def _default_hooks() -> BuildHooks:
    """组装不经过兼容门面的默认构建协作者。"""
    return BuildHooks(
        checkpoint_fingerprint=build_checkpoint_fingerprint,
        existing_chroma_healthy=_existing_chroma_healthy,
        load_manifest=load_incremental_manifest,
        read_enrich_mode=_read_enrich_mode,
        open_target=_open_code_vec_build_target,
        resumable_manifest=_resumable_manifest,
        discard_target=_discard_and_open_clean_full_target,
        collect_chunks=_collect_verified_node_chunks,
        delete_stale=_delete_stale_nodes,
        upsert=_upsert_with_checkpoints,
        verify=_verify_collection_ids,
        diff_manifest=_diff_manifest,
        write_json=write_json_atomic,
        write_checkpoint=write_checkpoint_meta,
        publish=commit_build,
        has_write_capacity=code_vec_collection_has_write_capacity,
        transfer_checkpoint_embeddings=transfer_checkpoint_embeddings,
    )


def _open_clean_target_after_bad_resume(
    target: _CodeVecBuildTarget,
    base: Path,
    project_id: str,
    hooks: BuildHooks,
) -> tuple[_CodeVecBuildTarget, dict]:
    """读取续跑 manifest；未发布目标无法证明完整时改用干净目标。"""
    try:
        return target, hooks.resumable_manifest(target)
    except (CollectionIntegrityError, RuntimeError):
        if target.build_id is None:
            raise
        return hooks.discard_target(target, base, project_id), {}


def _recover_incremental_delete_failure(
    target: _CodeVecBuildTarget,
    base: Path,
    project_id: str,
    fingerprint: dict[str, object],
    new_manifest: dict,
    hooks: BuildHooks,
) -> tuple[_CodeVecBuildTarget, dict, list[str], list[str]]:
    """增量删除失败时转 side-build，并废弃无法清理的续跑库。"""
    _close_writer_before_proof(target)
    target = hooks.open_target(base, project_id, full=True, fingerprint=fingerprint)
    target, persisted = _open_clean_target_after_bad_resume(target, base, project_id, hooks)
    changed, deleted = hooks.diff_manifest(persisted, new_manifest)
    try:
        hooks.delete_stale(target.collection, deleted, target.manifest_path)
    except RuntimeError:
        target = hooks.discard_target(target, base, project_id)
        persisted = {}
        changed, deleted = hooks.diff_manifest({}, new_manifest)
    return target, persisted, changed, deleted


def _build_locked(
    project_id: str,
    persist,
    *,
    incremental: bool,
    hooks: BuildHooks | None = None,
) -> int:
    """在已持项目写锁的前提下构建并发布代码向量索引。"""
    from codev_platform.agent.embed.registry import build_code_vec_embedder
    from codev_platform.core.config import load_config
    from codev_platform.core.repos import project_repo_specs

    operations = hooks or _default_hooks()
    recovery_operations = IncrementalRecoveryOperations(
        load_manifest=operations.load_manifest,
        write_json=operations.write_json,
        write_checkpoint=operations.write_checkpoint,
        transfer_checkpoint_embeddings=operations.transfer_checkpoint_embeddings,
    )
    capacity_operations = CapacityMigrationOperations(
        open_target=operations.open_target,
        has_write_capacity=operations.has_write_capacity,
        transfer_checkpoint_embeddings=operations.transfer_checkpoint_embeddings,
        write_json=operations.write_json,
        write_checkpoint=operations.write_checkpoint,
    )
    config = load_config()
    skip_kinds = _resolve_skip_kinds(config)
    embedder = build_code_vec_embedder(config)
    if embedder is None:
        raise RuntimeError(
            "embedder 不可用: 装 sentence-transformers + 配 models.embed_path(qwen-local), "
            "或设 recall.code_vec.embed_backend=remote 接 chroma daemon /embed。",
        )

    base = Path(persist)
    current_dir = resolve_current(base)
    current_manifest_path = current_dir / MANIFEST_NAME
    current_meta_path = current_dir / MANIFEST_META_NAME
    recovery_manifest_path = current_dir / RECOVERY_MANIFEST_NAME
    recover_revoked_incremental = incremental and not current_manifest_path.exists()
    repo_specs = project_repo_specs(project_id)
    enrich_now = bool(repo_specs)
    fingerprint = operations.checkpoint_fingerprint(
        config,
        skip_kinds=skip_kinds,
        enrich=enrich_now,
        chunk_policy=_code_vec_chunk_policy(CODE_VEC_CHROMA_STORAGE_POLICY_VERSION),
        repo_root=repo_specs[0].root if repo_specs else None,
    )
    full = (not incremental) or (not current_manifest_path.exists())
    old_manifest: dict = {}
    if not full:
        old_manifest, loaded = operations.load_manifest(current_manifest_path)
        full = not loaded
        if loaded:
            discard_recovery_manifest(recovery_manifest_path)
    if not full and incremental and not storage_policy_matches(current_meta_path):
        logger.warning("[code_vec] %s: Chroma 存储策略已升级，转全量 side-build", project_id)
        full = True
    if not full and incremental:
        old_enrich = operations.read_enrich_mode(current_meta_path)
        if old_enrich is not None and old_enrich != enrich_now:
            logger.warning(
                "[code_vec] %s: 源码富化模式 %s->%s(repo 解析翻转), 强制全量重建",
                project_id,
                old_enrich,
                enrich_now,
            )
            full = True
    if not full and incremental and not operations.existing_chroma_healthy(current_dir):
        logger.warning("[code_vec] %s: 当前 build 探活失败，转全量重建", project_id)
        full = True

    target_kwargs: dict[str, object] = {"full": full, "fingerprint": fingerprint}
    if full and CODE_VEC_CHROMA_STORAGE_POLICY_VERSION > 1:
        legacy_storage_policy_version = CODE_VEC_CHROMA_STORAGE_POLICY_VERSION - 1
        target_kwargs["migration_fingerprint"] = operations.checkpoint_fingerprint(
            config,
            skip_kinds=skip_kinds,
            enrich=enrich_now,
            chunk_policy=_code_vec_chunk_policy(legacy_storage_policy_version),
            repo_root=repo_specs[0].root if repo_specs else None,
        )
        target_kwargs["migration_storage_policy_version"] = legacy_storage_policy_version
    target = operations.open_target(base, project_id, **target_kwargs)
    if full:
        target, persisted_manifest = _open_clean_target_after_bad_resume(
            target,
            base,
            project_id,
            operations,
        )
    else:
        persisted_manifest = old_manifest

    logger.info(
        "[code_vec] %s: repos=%s (源码富化 %s)",
        project_id,
        [str(spec.root) for spec in repo_specs],
        "on" if repo_specs else "off",
    )
    new_manifest, text_by_id, meta_by_id = operations.collect_chunks(
        repo_specs,
        skip_kinds,
        None if full else target.manifest_path,
        project_id=project_id,
    )
    recovery_context = IncrementalRecoveryContext(
        project_id=project_id,
        current_dir=current_dir,
        current_meta_path=current_meta_path,
        recovery_manifest_path=recovery_manifest_path,
        fingerprint=fingerprint,
        new_manifest=new_manifest,
        text_by_id=text_by_id,
        meta_by_id=meta_by_id,
        batch_size=_UPSERT_BATCH,
    )
    if recover_revoked_incremental:
        target, persisted_manifest = reuse_revoked_incremental_vectors(
            target,
            context=recovery_context,
            operations=recovery_operations,
        )
    changed, deleted = operations.diff_manifest(persisted_manifest, new_manifest)
    capacity_context = CapacityMigrationContext(
        base=base,
        project_id=project_id,
        new_manifest=new_manifest,
        text_by_id=text_by_id,
        meta_by_id=meta_by_id,
        batch_size=_UPSERT_BATCH,
    )
    capacity_state = ensure_capacity_target(
        capacity_context,
        CapacityTargetState(target, persisted_manifest, changed, deleted),
        capacity_operations,
    )
    target = capacity_state.target
    persisted_manifest = capacity_state.persisted_manifest
    changed = capacity_state.changed
    deleted = capacity_state.deleted
    full = target.build_id is not None
    write_operations = max(target.write_operations, len(persisted_manifest))
    planned_operations = planned_write_operations(
        CapacityTargetState(target, persisted_manifest, changed, deleted),
    )
    # current 是原地增量：写前撤销成功标记，确保 SIGKILL 也不会暴露半写库。
    if not full and (changed or deleted):
        operations.write_json(recovery_manifest_path, persisted_manifest)
        target.manifest_path.unlink(missing_ok=True)
    try:
        operations.delete_stale(target.collection, deleted, target.manifest_path)
    except RuntimeError:
        if full:
            raise
        logger.warning("[code_vec] %s: 增量删除旧节点失败，转 full side-build 自愈", project_id)
        full = True
        target, persisted_manifest, changed, deleted = _recover_incremental_delete_failure(
            target,
            base,
            project_id,
            fingerprint,
            new_manifest,
            operations,
        )
        capacity_state = ensure_capacity_target(
            capacity_context,
            CapacityTargetState(target, persisted_manifest, changed, deleted),
            capacity_operations,
        )
        target = capacity_state.target
        persisted_manifest = capacity_state.persisted_manifest
        changed = capacity_state.changed
        deleted = capacity_state.deleted
        target, recovered_manifest = reuse_revoked_incremental_vectors(
            target,
            context=recovery_context,
            operations=recovery_operations,
        )
        if recovered_manifest:
            persisted_manifest = recovered_manifest
            changed, deleted = operations.diff_manifest(persisted_manifest, new_manifest)
        full = target.build_id is not None
        write_operations = max(target.write_operations, len(persisted_manifest))
        planned_operations = planned_write_operations(
            CapacityTargetState(target, persisted_manifest, changed, deleted),
        )

    deleted_set = set(deleted)
    persisted = {
        node_id: digest
        for node_id, digest in persisted_manifest.items()
        if node_id not in deleted_set
    }

    def upsert(active_target: _CodeVecBuildTarget) -> tuple[dict, int | None]:
        return operations.upsert(
            active_target,
            embedder,
            changed=changed,
            persisted=persisted,
            manifest_by_id=new_manifest,
            text_by_id=text_by_id,
            meta_by_id=meta_by_id,
            write_operations=write_operations + len(deleted),
        )

    try:
        try:
            persisted, embedding_dimension = upsert(target)
        except Exception as failure:
            if full:
                raise
            target, result = retry_incremental_upsert_after_short_read(
                target,
                failure,
                base=base,
                project_id=project_id,
                fingerprint=fingerprint,
                open_target=operations.open_target,
                attempt=upsert,
            )
            persisted, embedding_dimension = result
    except _CheckpointDimensionMismatch:
        if not full:
            target.manifest_path.unlink(missing_ok=True)
            raise
        logger.warning("[code_vec] %s: checkpoint 维度漂移，废弃 side-build 后全量自愈", project_id)
        target = operations.discard_target(target, base, project_id)
        changed, deleted, persisted = list(new_manifest), [], {}
        capacity_state = ensure_capacity_target(
            capacity_context,
            CapacityTargetState(target, persisted, changed, deleted),
            capacity_operations,
        )
        target = capacity_state.target
        persisted = capacity_state.persisted_manifest
        changed = capacity_state.changed
        deleted = capacity_state.deleted
        full = target.build_id is not None
        write_operations = max(target.write_operations, len(persisted))
        planned_operations = planned_write_operations(
            CapacityTargetState(target, persisted, changed, deleted),
        )
        persisted, embedding_dimension = operations.upsert(
            target,
            embedder,
            changed=changed,
            persisted=persisted,
            manifest_by_id=new_manifest,
            text_by_id=text_by_id,
            meta_by_id=meta_by_id,
            write_operations=write_operations + len(deleted),
        )
    except Exception:
        if not full:
            target.manifest_path.unlink(missing_ok=True)
        raise

    try:
        _close_writer_before_proof(target)
        operations.verify(target, new_manifest, target.manifest_path)
        if new_manifest and embedding_dimension is not None:
            operations.write_checkpoint(
                target.meta_path, target.fingerprint,
                embedding_dimension=embedding_dimension,
                checkpoint_entries=len(new_manifest),
                write_operations=planned_operations,
            )
        else:
            operations.write_json(target.meta_path, {"enrich": enrich_now,
                                  "storage_policy_version": CODE_VEC_CHROMA_STORAGE_POLICY_VERSION})
        # manifest 是 current 的成功 marker，必须最后恢复；full 还需随后原子切 pointer。
        operations.write_json(target.manifest_path, new_manifest)
        if full and target.build_id is not None:
            operations.publish(base, target.build_id)
        discard_recovery_manifest(recovery_manifest_path)
    except Exception:
        if not full:
            target.manifest_path.unlink(missing_ok=True)
        raise
    logger.info("[code_vec] %s: %s, 变更 %d / 删除 %d / 总 %d 节点 → %s", project_id,
                "full" if full else "incremental", len(changed), len(deleted),
                len(new_manifest), code_vec_collection_name(project_id))
    return len(changed)
