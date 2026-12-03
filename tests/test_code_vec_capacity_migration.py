"""code_vec 创建期 HNSW 容量迁移回归。"""

from __future__ import annotations

import pytest

from codev_platform.recall.code_vector_build_target import CodeVecBuildTarget
from codev_platform.recall.code_vector_capacity_migration import (
    CapacityMigrationContext,
    CapacityMigrationOperations,
    CapacityTargetState,
    ensure_capacity_target,
)


def _target(
    tmp_path,
    name: str,
    collection: object,
    *,
    build_id: str | None,
    resumed: bool,
    embedding_dimension: int | None,
    write_operations: int = 0,
    close_writer=lambda: None,
) -> CodeVecBuildTarget:
    directory = tmp_path / name
    directory.mkdir()
    return CodeVecBuildTarget(
        build_dir=directory,
        manifest_path=directory / ".manifest.json",
        meta_path=directory / ".manifest.meta.json",
        collection=collection,
        build_id=build_id,
        resumed=resumed,
        fingerprint={"target_commit": "demo"},
        embedding_dimension=embedding_dimension,
        close_writer=close_writer,
        write_operations=write_operations,
    )


def _context(tmp_path, *, new_manifest, text_by_id, meta_by_id):
    return CapacityMigrationContext(
        base=tmp_path,
        project_id="demo",
        new_manifest=new_manifest,
        text_by_id=text_by_id,
        meta_by_id=meta_by_id,
        batch_size=64,
    )


def test容量迁移只复制仍与当前源码一致的checkpoint(tmp_path) -> None:
    events: list[object] = []
    source_collection = object()
    replacement_collection = object()
    source = _target(
        tmp_path,
        "legacy",
        source_collection,
        build_id="legacy",
        resumed=True,
        embedding_dimension=3,
        write_operations=100,
        close_writer=lambda: events.append("source_closed"),
    )
    replacement = _target(
        tmp_path,
        "capacity-safe",
        replacement_collection,
        build_id="capacity-safe",
        resumed=False,
        embedding_dimension=None,
    )
    opened: list[dict] = []
    copied: list[list[str]] = []
    checkpoints: list[dict] = []

    def open_target(*_args, **kwargs):
        opened.append(kwargs)
        return replacement

    def transfer(_source, _target, node_ids, **kwargs) -> None:
        copied.append(node_ids)
        kwargs["on_committed"](node_ids)

    operations = CapacityMigrationOperations(
        open_target=open_target,
        has_write_capacity=lambda collection: collection is replacement_collection,
        transfer_checkpoint_embeddings=transfer,
        write_json=lambda _path, value: events.append(("manifest", dict(value))),
        write_checkpoint=lambda _path, _fingerprint, **kwargs: checkpoints.append(kwargs),
    )
    state = CapacityTargetState(
        source,
        {"keep": "a" * 40, "changed": "b" * 40, "deleted": "c" * 40},
        ["changed", "new"],
        ["deleted"],
    )
    context = _context(
        tmp_path,
        new_manifest={"keep": "a" * 40, "changed": "d" * 40, "new": "e" * 40},
        text_by_id={"keep": "keep", "changed": "changed", "new": "new"},
        meta_by_id={"keep": {}, "changed": {}, "new": {}},
    )

    result = ensure_capacity_target(context, state, operations)

    assert opened == [{
        "full": True,
        "fingerprint": source.fingerprint,
        "allow_resume": False,
        "preserve_existing_builds": True,
    }]
    assert copied == [["keep"]]
    assert result.target is not replacement
    assert result.target.embedding_dimension == 3
    assert result.target.write_operations == 1
    assert result.persisted_manifest == {"keep": "a" * 40}
    assert result.changed == ["changed", "new"]
    assert result.deleted == []
    assert events == [("manifest", {"keep": "a" * 40}), "source_closed"]
    assert checkpoints == [{
        "embedding_dimension": 3,
        "checkpoint_entries": 1,
        "write_operations": 1,
    }]
    assert source.build_dir.exists()


def test空side_build按创建期容量替换且不触碰已有checkpoint(tmp_path) -> None:
    events: list[str] = []
    initial_collection = object()
    replacement_collection = object()
    source = _target(
        tmp_path,
        "empty",
        initial_collection,
        build_id="empty",
        resumed=False,
        embedding_dimension=None,
        close_writer=lambda: events.append("source_closed"),
    )
    replacement = _target(
        tmp_path,
        "capacity-safe",
        replacement_collection,
        build_id="capacity-safe",
        resumed=False,
        embedding_dimension=None,
    )
    operations = CapacityMigrationOperations(
        open_target=lambda *_args, **_kwargs: replacement,
        has_write_capacity=lambda collection: collection is replacement_collection,
        transfer_checkpoint_embeddings=lambda *_args, **_kwargs: pytest.fail("不应迁移空目标"),
        write_json=lambda *_args, **_kwargs: None,
        write_checkpoint=lambda *_args, **_kwargs: None,
    )
    state = CapacityTargetState(source, {}, ["new"], [])
    context = _context(
        tmp_path,
        new_manifest={"new": "a" * 40},
        text_by_id={"new": "text"},
        meta_by_id={"new": {}},
    )

    result = ensure_capacity_target(context, state, operations)

    assert result.target is replacement
    assert result.persisted_manifest == {}
    assert result.changed == ["new"]
    assert not source.build_dir.exists()
    assert events == ["source_closed"]


def test有checkpoint但缺少维度时拒绝迁移并保留旧目录(tmp_path) -> None:
    events: list[str] = []
    source = _target(
        tmp_path,
        "legacy",
        object(),
        build_id="legacy",
        resumed=True,
        embedding_dimension=None,
        close_writer=lambda: events.append("source_closed"),
    )
    operations = CapacityMigrationOperations(
        open_target=lambda *_args, **_kwargs: pytest.fail("缺少维度时不得创建目标"),
        has_write_capacity=lambda *_args, **_kwargs: False,
        transfer_checkpoint_embeddings=lambda *_args, **_kwargs: None,
        write_json=lambda *_args, **_kwargs: None,
        write_checkpoint=lambda *_args, **_kwargs: None,
    )
    state = CapacityTargetState(source, {"keep": "a" * 40}, ["new"], [])
    context = _context(
        tmp_path,
        new_manifest={"keep": "a" * 40, "new": "b" * 40},
        text_by_id={"keep": "keep", "new": "new"},
        meta_by_id={"keep": {}, "new": {}},
    )

    with pytest.raises(RuntimeError, match="缺少 checkpoint 嵌入维度"):
        ensure_capacity_target(context, state, operations)

    assert source.build_dir.exists()
    assert events == ["source_closed"]


def test迁移写入失败时关闭新旧目标并保留旧checkpoint(tmp_path) -> None:
    events: list[str] = []
    source = _target(
        tmp_path,
        "legacy",
        object(),
        build_id="legacy",
        resumed=True,
        embedding_dimension=2,
        close_writer=lambda: events.append("source_closed"),
    )
    replacement = _target(
        tmp_path,
        "capacity-safe",
        object(),
        build_id="capacity-safe",
        resumed=False,
        embedding_dimension=None,
        close_writer=lambda: events.append("target_closed"),
    )

    def fail_transfer(*_args, **_kwargs) -> None:
        raise OSError("copy failed")

    operations = CapacityMigrationOperations(
        open_target=lambda *_args, **_kwargs: replacement,
        has_write_capacity=lambda collection: collection is replacement.collection,
        transfer_checkpoint_embeddings=fail_transfer,
        write_json=lambda *_args, **_kwargs: None,
        write_checkpoint=lambda *_args, **_kwargs: None,
    )
    state = CapacityTargetState(source, {"keep": "a" * 40}, ["new"], [])
    context = _context(
        tmp_path,
        new_manifest={"keep": "a" * 40, "new": "b" * 40},
        text_by_id={"keep": "keep", "new": "new"},
        meta_by_id={"keep": {}, "new": {}},
    )

    with pytest.raises(OSError, match="copy failed"):
        ensure_capacity_target(context, state, operations)

    assert source.build_dir.exists()
    assert replacement.build_dir.exists()
    assert events == ["target_closed", "source_closed"]
