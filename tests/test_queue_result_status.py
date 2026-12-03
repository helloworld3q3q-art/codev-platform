"""队列终态 result_status 真值测试（空转记完成 bug 的契约回归）。

背景（2026-12-02 定案）：一切终态曾被硬编码 result_status="completed" —— 输入守卫
fail-closed / 依赖阻断等"失败"路径在队列 result 文件里谎报"完成"，与 manifest
（status=failed）直接矛盾。契约：result_status 必须描述真实 outcome
（completed/failed/discarded；superseded 由 publish permit 内部判定）。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from codev_platform.reindex.attempts import AttemptOutcome
from codev_platform.reindex.file_queue import FileSpoolQueue
from codev_platform.reindex.orchestrator_finalizer import _publish_outcome
from codev_platform.reindex.queue_ports import (
    RESULT_STATUSES,
    JobMeta,
    validate_result_status,
)


def _enqueue(queue: FileSpoolQueue, *, commit: str) -> None:
    queue.enqueue("demo-workspace", "ingest", JobMeta(source="hook", target_commit=commit))


def _claim_legacy(queue: FileSpoolQueue):
    jobs = queue.pending(None, limit=1)
    assert len(jobs) == 1
    return jobs[0]


def _claim_v2(queue: FileSpoolQueue):
    claims = queue.claim(owner_token="w1", projects=None, limit=1, timeout_sec=5.0)
    assert len(claims) == 1
    return claims[0]


def _result_status(tmp_path) -> str:
    payload = json.loads(
        (tmp_path / "results" / "demo-workspace__ingest.json").read_text(encoding="utf-8")
    )
    return payload["result_status"]


def test_validate_result_status_vocabulary():
    assert RESULT_STATUSES == frozenset({"completed", "failed", "discarded"})
    for value in ("completed", "failed", "discarded"):
        assert validate_result_status(value) == value
    for bad in (None, "", "superseded", "COMPLETED", 1, ["failed"]):
        with pytest.raises(ValueError):
            validate_result_status(bad)


def test_complete_records_failed_outcome(tmp_path):
    """核心断言：失败终态不再谎报 completed。"""
    queue = FileSpoolQueue(tmp_path)
    _enqueue(queue, commit="a" * 40)
    job = _claim_legacy(queue)
    assert queue.complete(job, outcome="failed") is True
    assert _result_status(tmp_path) == "failed"


def test_complete_records_discarded_outcome(tmp_path):
    queue = FileSpoolQueue(tmp_path)
    _enqueue(queue, commit="b" * 40)
    job = _claim_legacy(queue)
    assert queue.complete(job, outcome="discarded") is True
    assert _result_status(tmp_path) == "discarded"


def test_complete_default_stays_completed_for_happy_path(tmp_path):
    queue = FileSpoolQueue(tmp_path)
    _enqueue(queue, commit="c" * 40)
    job = _claim_legacy(queue)
    assert queue.complete(job) is True
    assert _result_status(tmp_path) == "completed"


def test_complete_rejects_invalid_outcome(tmp_path):
    queue = FileSpoolQueue(tmp_path)
    _enqueue(queue, commit="d" * 40)
    job = _claim_legacy(queue)
    with pytest.raises(ValueError):
        queue.complete(job, outcome="superseded")
    assert queue.complete(job, outcome="completed") is True


def test_begin_publish_records_failed_outcome(tmp_path):
    queue = FileSpoolQueue(tmp_path)
    commit = "e" * 40
    _enqueue(queue, commit=commit)
    claim = _claim_v2(queue)
    with queue.begin_publish(
        claim,
        desired_revision=commit,
        timeout_sec=5.0,
        outcome="failed",
    ) as permit:
        assert permit.superseded is False
        assert permit.ack() is True
    assert _result_status(tmp_path) == "failed"


def test_begin_publish_superseded_still_wins(tmp_path):
    """superseded 语义不变：pending 换代时 outcome 被覆盖为 superseded。"""
    queue = FileSpoolQueue(tmp_path)
    commit = "f" * 40
    _enqueue(queue, commit=commit)
    claim = _claim_v2(queue)
    _enqueue(queue, commit="1" * 40)  # pending 换代
    with queue.begin_publish(
        claim,
        desired_revision=commit,
        timeout_sec=5.0,
        outcome="failed",
    ) as permit:
        assert permit.superseded is True
        assert permit.ack() is True
    assert _result_status(tmp_path) == "superseded"


def test_publish_outcome_derivation():
    """orchestrator 发布收尾：SUCCEEDED→completed，其余/None→failed。"""
    succeeded = SimpleNamespace(result=SimpleNamespace(outcome=AttemptOutcome.SUCCEEDED))
    failed = SimpleNamespace(result=SimpleNamespace(outcome=AttemptOutcome.FAILED))
    assert _publish_outcome(succeeded) == "completed"  # type: ignore[arg-type]
    assert _publish_outcome(failed) == "failed"  # type: ignore[arg-type]
    assert _publish_outcome(None) == "failed"
