"""code_vec 增量 manifest 的有界 schema 与失败分级 codec。

失败语义分级（2026-12-02）：
- 文件不存在：首次构建/无基线 -> ({}, False) 正常全量，不告警；
- **瞬时 I/O 故障**（disk I/O / 占用 / 抖动，OSError）：抛 ManifestReadTransientError，
  **不删文件**、由调用方按可重试失败收场 —— 保住 manifest 即保住增量基线，
  杜绝"磁盘抖一下赔一次全量重建"；
- 真损坏（解码/schema/超限）：fail-closed（unlink + 转全量），宁可全量不带伤增量。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

MAX_MANIFEST_BYTES = 64 * 1024 * 1024
MAX_MANIFEST_ENTRIES = 1_000_000
MAX_NODE_ID_CHARS = 4_096


class ManifestReadTransientError(OSError):
    """manifest 读取遇瞬时 I/O 故障；文件未被判定损坏，调用方应按可重试失败处理。"""


def valid_code_vector_manifest(value: object) -> bool:
    if type(value) is not dict or len(value) > MAX_MANIFEST_ENTRIES:
        return False
    schema_valid = all(
        type(node_id) is str
        and 0 < len(node_id) <= MAX_NODE_ID_CHARS
        and type(digest) is str
        and len(digest) == 40
        and all(char in "0123456789abcdef" for char in digest)
        for node_id, digest in value.items()
    )
    return schema_valid and _encoded_size_within_limit(value)


def _encoded_size_within_limit(value: dict) -> bool:
    """按编码后 JSON 字节计数,防超大字符串伪装绕过条目数上限"""
    encoder = json.JSONEncoder(ensure_ascii=False)
    size = 0
    for chunk in encoder.iterencode(value):
        size += len(chunk.encode("utf-8"))
        if size > MAX_MANIFEST_BYTES:
            return False
    return True


def load_incremental_manifest(manifest_path: Path) -> tuple[dict, bool]:
    """读取/校验增量 manifest；失败分级见模块 docstring。"""
    try:
        if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
            raise ValueError("manifest too large")
        value = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, False
    except OSError as exc:  # 瞬时 I/O：保留文件，抛出可重试
        raise ManifestReadTransientError(f"manifest 读取瞬时失败: {exc}") from exc
    except Exception:  # noqa: BLE001 - 解码/编码类损坏 fail-closed
        manifest_path.unlink(missing_ok=True)
        logger.warning("[code_vec] manifest 损坏, 转全量重建")
        return {}, False
    if not valid_code_vector_manifest(value):
        manifest_path.unlink(missing_ok=True)
        logger.warning("[code_vec] manifest schema 无效, 转全量重建")
        return {}, False
    return value, True


__all__ = [
    "MAX_MANIFEST_BYTES",
    "MAX_MANIFEST_ENTRIES",
    "MAX_NODE_ID_CHARS",
    "ManifestReadTransientError",
    "load_incremental_manifest",
    "valid_code_vector_manifest",
]
