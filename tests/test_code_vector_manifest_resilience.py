"""code_vec manifest 抗瞬时 I/O 故障测试（失败分级 codec）。

核心保证：瞬时 OSError 不删 manifest（增量基线保全）且抛可重试异常；
FileNotFoundError = 正常全量；真损坏维持 fail-closed（unlink）；写侧原子性中断不毁原文件。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from codev_platform.recall.code_vector_manifest import (
    ManifestReadTransientError,
    load_incremental_manifest,
)
from codev_platform.recall.code_vector_io import write_json_atomic

VALID = {"nodeA": "a" * 40, "nodeB": "b" * 40}


def _write(path: Path, payload: str) -> Path:
    path.write_text(payload, encoding="utf-8")
    return path


def test_valid_manifest_loads(tmp_path):
    p = _write(tmp_path / "m.json", json.dumps(VALID))
    value, ok = load_incremental_manifest(p)
    assert ok is True and value == VALID
    assert p.exists()


def test_missing_manifest_is_plain_full_build(tmp_path):
    value, ok = load_incremental_manifest(tmp_path / "absent.json")
    assert (value, ok) == ({}, False)


def test_transient_oserror_keeps_manifest_and_raises(tmp_path):
    """核心断言：磁盘瞬时故障不销毁增量基线。"""
    p = _write(tmp_path / "m.json", json.dumps(VALID))

    def broken_read(self, *args, **kwargs):
        raise OSError(5, "Input/output error")

    original = Path.read_text
    Path.read_text = broken_read  # type: ignore[assignment]
    try:
        with pytest.raises(ManifestReadTransientError):
            load_incremental_manifest(p)
    finally:
        Path.read_text = original  # type: ignore[assignment]
    assert p.exists()  # 文件保留 = 增量基线保全
    assert json.loads(p.read_text(encoding="utf-8")) == VALID


def test_corrupt_json_unlinks_and_falls_back(tmp_path):
    p = _write(tmp_path / "m.json", "{broken json")
    value, ok = load_incremental_manifest(p)
    assert (value, ok) == ({}, False)
    assert not p.exists()  # 真损坏 fail-closed 语义不变


def test_invalid_schema_unlinks_and_falls_back(tmp_path):
    p = _write(tmp_path / "m.json", json.dumps({"node": "too-short-digest"}))
    value, ok = load_incremental_manifest(p)
    assert (value, ok) == ({}, False)
    assert not p.exists()


def test_oversized_manifest_unlinks_and_falls_back(tmp_path, monkeypatch):
    import codev_platform.recall.code_vector_manifest as M

    monkeypatch.setattr(M, "MAX_MANIFEST_BYTES", 8)
    p = _write(tmp_path / "m.json", json.dumps(VALID))
    value, ok = load_incremental_manifest(p)
    assert (value, ok) == ({}, False)
    assert not p.exists()


def test_atomic_write_interrupted_keeps_original(tmp_path, monkeypatch):
    """写侧原子性：替换前中断不破坏原文件。"""
    p = _write(tmp_path / "m.json", json.dumps(VALID))

    def broken_replace(*args, **kwargs):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr("codev_platform.recall.code_vector_io.os.replace", broken_replace)
    with pytest.raises(OSError):
        write_json_atomic(p, {"node": "a" * 40})
    assert json.loads(p.read_text(encoding="utf-8")) == VALID  # 原文件完好
    assert list(tmp_path.glob("*.tmp")) == []  # 无残留临时文件
