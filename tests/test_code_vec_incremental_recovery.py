"""CodeVec 原地增量 522 恢复边界回归。"""

from __future__ import annotations

import json
import sys

import pytest

from codev_platform.recall.code_vector_build_target import CodeVecBuildTarget
from codev_platform.recall.code_vector_checkpoint import write_checkpoint_meta
from codev_platform.recall.code_vector_incremental_recovery import (
    CodeVecRecoverySource,
    IncrementalRecoveryContext,
    IncrementalRecoveryOperations,
    open_revoked_incremental_recovery_source,
    retry_incremental_upsert_after_short_read,
    reuse_revoked_incremental_vectors,
)
from codev_platform.recall.code_vector_io import write_json_atomic
from codev_platform.recall.code_vector_manifest import load_incremental_manifest


def _fingerprint() -> dict[str, object]:
    return {
        "schema_version": 1,
        "target_commit": "a" * 40,
        "runtime_revision": "b" * 40,
        "config_digest": "c" * 64,
        "embed_backend": "remote",
        "embed_model_stamp": "d" * 64,
        "embed_device": "cpu",
        "embed_max_seq_length": 512,
        "chunk_policy": "e" * 64,
        "skip_kinds": ["file", "import", "variable"],
        "enrich": False,
    }


def _target(directory, *, build_id: str | None, close=lambda: None) -> CodeVecBuildTarget:
    return CodeVecBuildTarget(
        build_dir=directory,
        manifest_path=directory / ".manifest.json",
        meta_path=directory / ".manifest.meta.json",
        collection=object(),
        build_id=build_id,
        resumed=False,
        fingerprint=_fingerprint(),
        embedding_dimension=None,
        close_writer=close,
    )


def _operations(
    transfer,
    *,
    write_json=write_json_atomic,
    write_checkpoint=write_checkpoint_meta,
) -> IncrementalRecoveryOperations:
    return IncrementalRecoveryOperations(
        load_manifest=load_incremental_manifest,
        write_json=write_json,
        write_checkpoint=write_checkpoint,
        transfer_checkpoint_embeddings=transfer,
    )


def _recovery_context(
    current,
    recovery,
    fingerprint: dict[str, object],
    new_manifest: dict[str, str],
) -> IncrementalRecoveryContext:
    return IncrementalRecoveryContext(
        project_id="demo",
        current_dir=current,
        current_meta_path=current / ".manifest.meta.json",
        recovery_manifest_path=recovery,
        fingerprint=fingerprint,
        new_manifest=new_manifest,
        text_by_id={node_id: f"{node_id} text" for node_id in new_manifest},
        meta_by_id={node_id: {} for node_id in new_manifest},
        batch_size=64,
    )


def _seed_recovery_checkpoint(
    current,
    fingerprint: dict[str, object],
    manifest: dict[str, str],
):
    recovery = current / ".manifest.recovery.json"
    recovery.write_text(json.dumps(manifest), encoding="utf-8")
    write_checkpoint_meta(
        current / ".manifest.meta.json",
        fingerprint,
        embedding_dimension=2,
        checkpoint_entries=len(manifest),
    )
    return recovery


def _sqlite_short_read() -> Exception:
    return type(
        "InternalError",
        (Exception,),
        {"__module__": "chromadb.errors"},
    )("Query error: Database error: error returned from database: (code: 522) disk I/O error")


def test_522耗尽后仅刷新current写端并重试一次(tmp_path) -> None:
    current = _target(tmp_path, build_id=None)
    refreshed = _target(tmp_path, build_id=None)
    events: list[str] = []
    current = _target(tmp_path, build_id=None, close=lambda: events.append("closed"))

    target, result = retry_incremental_upsert_after_short_read(
        current,
        _sqlite_short_read(),
        base=tmp_path.parent,
        project_id="demo",
        fingerprint=_fingerprint(),
        open_target=lambda *_args, **_kwargs: events.append("opened") or refreshed,
        attempt=lambda active: events.append("retried") or ({"node": "a" * 40}, 1),
    )

    assert target is refreshed
    assert result == ({"node": "a" * 40}, 1)
    assert events == ["closed", "opened", "retried"]


def test_非精确522不刷新current写端(tmp_path) -> None:
    events: list[str] = []
    current = _target(tmp_path, build_id=None, close=lambda: events.append("closed"))

    with pytest.raises(RuntimeError, match="other"):
        retry_incremental_upsert_after_short_read(
            current,
            RuntimeError("other"),
            base=tmp_path.parent,
            project_id="demo",
            fingerprint=_fingerprint(),
            open_target=lambda *_args, **_kwargs: pytest.fail("不应重开写端"),
            attempt=lambda _target: pytest.fail("不应重试 upsert"),
        )

    assert events == []


def test撤销current恢复来源只读打开既有collection(monkeypatch, tmp_path) -> None:
    calls: list[object] = []
    sentinel = object()

    class Client:
        def __init__(self, *, path: str) -> None:
            calls.append(("client", path))

        def get_collection(self, name: str):
            calls.append(("get", name))
            return sentinel

        def close(self) -> None:
            calls.append("closed")

    monkeypatch.setitem(sys.modules, "chromadb", type("Chroma", (), {
        "PersistentClient": Client,
    }))

    source = open_revoked_incremental_recovery_source(tmp_path, "demo")
    source.close()

    assert source.collection is sentinel
    assert calls == [
        ("client", str(tmp_path)),
        ("get", "demo__code_vec"),
        "closed",
    ]


def test撤销current后仅复制内容未变的已证明向量(tmp_path) -> None:
    current = tmp_path / "current"
    side = tmp_path / "side"
    current.mkdir()
    side.mkdir()
    fingerprint = _fingerprint()
    old = {
        "keep": "a" * 40,
        "changed": "b" * 40,
        "deleted": "c" * 40,
    }
    new = {
        "keep": "a" * 40,
        "changed": "d" * 40,
        "added": "e" * 40,
    }
    recovery = _seed_recovery_checkpoint(current, fingerprint, old)
    closed: list[bool] = []
    transferred: list[list[str]] = []

    def transfer(_source, _target, node_ids, **kwargs) -> None:
        transferred.append(node_ids)
        kwargs["on_committed"](node_ids)

    target, copied = reuse_revoked_incremental_vectors(
        _target(side, build_id="side"),
        context=_recovery_context(current, recovery, fingerprint, new),
        operations=_operations(transfer),
        source_opener=lambda _dir, _project: CodeVecRecoverySource(
            collection=object(), close=lambda: closed.append(True),
        ),
    )

    assert transferred == [["keep"]]
    assert copied == {"keep": "a" * 40}
    assert target.embedding_dimension == 2
    assert target.write_operations == 1
    assert closed == [True]
    assert json.loads(target.manifest_path.read_text(encoding="utf-8")) == copied


def test撤销current来源读取失败时保留已提交checkpoint并继续(tmp_path) -> None:
    current = tmp_path / "current"
    side = tmp_path / "side"
    current.mkdir()
    side.mkdir()
    fingerprint = _fingerprint()
    old = {"keep": "a" * 40, "another": "b" * 40}
    recovery = _seed_recovery_checkpoint(current, fingerprint, old)
    closed: list[bool] = []

    def transfer(_source, _target, node_ids, **kwargs) -> None:
        kwargs["on_committed"]([node_ids[0]])
        raise RuntimeError("source short read")

    _target_after, copied = reuse_revoked_incremental_vectors(
        _target(side, build_id="side"),
        context=_recovery_context(current, recovery, fingerprint, old),
        operations=_operations(transfer),
        source_opener=lambda _dir, _project: CodeVecRecoverySource(
            collection=object(), close=lambda: closed.append(True),
        ),
    )

    assert copied == {"keep": "a" * 40}
    assert closed == [True]
    assert json.loads((side / ".manifest.json").read_text(encoding="utf-8")) == copied


def test_checkpoint落盘失败不把未证明向量交给后续构建(tmp_path) -> None:
    current = tmp_path / "current"
    side = tmp_path / "side"
    current.mkdir()
    side.mkdir()
    fingerprint = _fingerprint()
    manifest = {"keep": "a" * 40}
    recovery = _seed_recovery_checkpoint(current, fingerprint, manifest)
    closed: list[bool] = []

    def transfer(_source, _target, node_ids, **kwargs) -> None:
        kwargs["on_committed"](node_ids)

    def fail_checkpoint(*_args, **_kwargs) -> None:
        raise OSError("checkpoint write failed")

    target, copied = reuse_revoked_incremental_vectors(
        _target(side, build_id="side"),
        context=_recovery_context(current, recovery, fingerprint, manifest),
        operations=_operations(transfer, write_checkpoint=fail_checkpoint),
        source_opener=lambda _dir, _project: CodeVecRecoverySource(
            collection=object(), close=lambda: closed.append(True),
        ),
    )

    assert copied == {}
    assert target.embedding_dimension is None
    assert target.write_operations == 0
    assert closed == [True]
