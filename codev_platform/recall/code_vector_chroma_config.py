"""code_vec Chroma collection 的写入安全配置。"""

from __future__ import annotations

from collections.abc import Mapping

from codev_platform.recall.code_vector_paths import code_vec_collection_name


CODE_VEC_CHROMA_STORAGE_POLICY_VERSION = 3
_HNSW_BATCH_SIZE = 128
_HNSW_SYNC_THRESHOLD = 4_096
_HNSW_BATCH_SIZE_KEY = "hnsw:batch_size"
_HNSW_SYNC_THRESHOLD_KEY = "hnsw:sync_threshold"


def code_vec_hnsw_write_settings() -> dict[str, int]:
    """返回已在 Chroma 1.5.9 实测过的有界 HNSW 同步 profile。"""
    return {
        "batch_size": _HNSW_BATCH_SIZE,
        "sync_threshold": _HNSW_SYNC_THRESHOLD,
    }


def code_vec_collection_metadata() -> dict[str, int | str]:
    """创建期写入策略：Rust 持久化实现从 legacy metadata 读取 HNSW 阈值。"""
    settings = code_vec_hnsw_write_settings()
    return {
        "hnsw:space": "cosine",
        _HNSW_BATCH_SIZE_KEY: settings["batch_size"],
        _HNSW_SYNC_THRESHOLD_KEY: settings["sync_threshold"],
    }


def code_vec_collection_configuration() -> dict[str, dict[str, int | str]]:
    """同步声明新版 Chroma collection 配置，保持 API 兼容。"""
    settings = code_vec_hnsw_write_settings()
    return {
        "hnsw": {
            "space": "cosine",
            **settings,
        }
    }


def code_vec_collection_has_write_capacity(collection: object) -> bool:
    """仅接受创建期 metadata 已证明使用当前有界写入 profile 的 collection。"""
    metadata = getattr(collection, "metadata", None)
    if not isinstance(metadata, Mapping):
        return False
    settings = code_vec_hnsw_write_settings()
    return (
        metadata.get("hnsw:space") == "cosine"
        and metadata.get(_HNSW_BATCH_SIZE_KEY) == settings["batch_size"]
        and metadata.get(_HNSW_SYNC_THRESHOLD_KEY) == settings["sync_threshold"]
    )


def open_code_vec_collection(
    client: object,
    project_id: str,
):
    """以唯一安全策略获取项目专属 collection。"""
    return client.get_or_create_collection(
        name=code_vec_collection_name(project_id),
        metadata=code_vec_collection_metadata(),
        configuration=code_vec_collection_configuration(),
    )


__all__ = [
    "CODE_VEC_CHROMA_STORAGE_POLICY_VERSION",
    "code_vec_hnsw_write_settings",
    "code_vec_collection_configuration",
    "code_vec_collection_metadata",
    "code_vec_collection_has_write_capacity",
    "open_code_vec_collection",
]
