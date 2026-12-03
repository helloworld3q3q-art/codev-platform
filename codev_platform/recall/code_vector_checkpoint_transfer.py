"""未发布 code_vec side-build 的已验证向量迁移。"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from codev_platform.chroma.collection_integrity import (
    upsert_with_transient_compaction_retry,
)


class CheckpointVectorTransferError(RuntimeError):
    """checkpoint 向量无法无损转移。"""


def _ordered_embeddings(
    value: object,
    expected_ids: list[str],
    expected_dimension: int,
) -> list[object]:
    if not isinstance(value, Mapping):
        raise CheckpointVectorTransferError("checkpoint 向量读取结果无效")
    ids = value.get("ids")
    embeddings = value.get("embeddings")
    if (
        not isinstance(ids, list)
        or any(type(node_id) is not str for node_id in ids)
        or len(ids) != len(expected_ids)
        or len(ids) != len(set(ids))
        or set(ids) != set(expected_ids)
    ):
        raise CheckpointVectorTransferError("checkpoint 向量 ID 与 manifest 不一致")
    try:
        if embeddings is None or len(embeddings) != len(ids):
            raise CheckpointVectorTransferError("checkpoint 向量数量不一致")
        by_id = {node_id: embeddings[index] for index, node_id in enumerate(ids)}
    except (TypeError, IndexError) as exc:
        raise CheckpointVectorTransferError("checkpoint 向量读取结果无效") from exc
    ordered = [by_id[node_id] for node_id in expected_ids]
    for embedding in ordered:
        if isinstance(embedding, (str, bytes)):
            raise CheckpointVectorTransferError("checkpoint 向量维度无效")
        try:
            dimension = len(embedding)
        except TypeError as exc:
            raise CheckpointVectorTransferError("checkpoint 向量维度无效") from exc
        if dimension != expected_dimension:
            raise CheckpointVectorTransferError("checkpoint 向量维度不一致")
    return ordered


def transfer_checkpoint_embeddings(
    source_collection: object,
    target_collection: object,
    node_ids: list[str],
    *,
    text_by_id: Mapping[str, str],
    meta_by_id: Mapping[str, dict],
    expected_dimension: int,
    on_committed: Callable[[list[str]], None],
    batch_size: int,
) -> None:
    """按 checkpoint 批次复制已验证嵌入，并把提交确认交回构建编排层。"""
    if type(batch_size) is not int or batch_size <= 0:
        raise ValueError("checkpoint 向量迁移批次无效")
    getter = getattr(source_collection, "get", None)
    if not callable(getter):
        raise CheckpointVectorTransferError("源 collection 不支持读取 checkpoint 向量")
    for offset in range(0, len(node_ids), batch_size):
        batch_ids = node_ids[offset : offset + batch_size]
        embeddings = _ordered_embeddings(
            getter(ids=batch_ids, include=["embeddings"]),
            batch_ids,
            expected_dimension,
        )
        try:
            documents = [text_by_id[node_id] for node_id in batch_ids]
            metadatas = [meta_by_id[node_id] for node_id in batch_ids]
        except KeyError as exc:
            raise CheckpointVectorTransferError("checkpoint 向量缺少当前源码文本") from exc
        upsert_with_transient_compaction_retry(
            target_collection,
            batch_ids,
            embeddings,
            documents,
            metadatas,
        )
        on_committed(batch_ids)


__all__ = ["CheckpointVectorTransferError", "transfer_checkpoint_embeddings"]
