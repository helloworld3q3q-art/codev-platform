"""Chroma collection 通用 ID 集完整性校验测试。"""
from __future__ import annotations

import pytest

import codev_platform.chroma.collection_integrity as collection_integrity
from codev_platform.chroma.collection_integrity import (
    CollectionProbeUnavailableError,
    delete_collection_ids,
    is_vector_id_divergence_error,
    upsert_with_transient_compaction_retry,
    verify_collection_ids,
)


class _PagedCollection:
    def __init__(self, ids: list[str]) -> None:
        self._ids = ids
        self.offsets: list[int] = []

    def count(self) -> int:
        return len(self._ids)

    def get(self, *, limit: int, offset: int, include: list[str]):
        assert include == []
        self.offsets.append(offset)
        return {"ids": self._ids[offset:offset + limit]}


class _CountOverrideCollection(_PagedCollection):
    def __init__(self, ids: list[str], count_value) -> None:
        super().__init__(ids)
        self._count_value = count_value

    def count(self):
        return self._count_value


class _RaisingCountCollection(_PagedCollection):
    def count(self) -> int:
        raise OSError("compaction unavailable")


class _BrokenPageCollection(_PagedCollection):
    def __init__(self, ids: list[str], page: list[str]) -> None:
        super().__init__(ids)
        self._page = page

    def get(self, *, limit: int, offset: int, include: list[str]):
        self.offsets.append(offset)
        return {"ids": self._page}


_ChromaInvalidArgumentError = type(
    "InvalidArgumentError",
    (Exception,),
    {"__module__": "chromadb.errors"},
)

_ChromaInternalError = type(
    "InternalError",
    (Exception,),
    {"__module__": "chromadb.errors"},
)


@pytest.mark.parametrize(
    "message",
    [
        "Error executing plan: Internal error: Error finding id",
        "Error executing plan: Internal error: Error finding id private-id",
    ],
)
def test_vector_id_divergence_error_只识别chroma内部错误(message) -> None:
    assert is_vector_id_divergence_error(_ChromaInternalError(message)) is True


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError("Error executing plan: Internal error: Error finding id"),
        _ChromaInternalError("other Chroma error"),
        type("InvalidArgumentError", (Exception,), {"__module__": "chromadb.errors"})(
            "Error executing plan: Internal error: Error finding id"
        ),
    ],
)
def test_vector_id_divergence_error_不扩大到相似异常(failure) -> None:
    assert is_vector_id_divergence_error(failure) is False


class _DeleteSequenceCollection:
    def __init__(self, failures: list[Exception]) -> None:
        self._failures = failures
        self.calls: list[list[str]] = []

    def delete(self, *, ids: list[str]) -> None:
        self.calls.append(ids)
        if self._failures:
            raise self._failures.pop(0)


class _UpsertSequenceCollection:
    def __init__(self, failures: list[Exception]) -> None:
        self._failures = failures
        self.calls: list[dict[str, object]] = []

    def upsert(self, **kwargs: object) -> None:
        self.calls.append(kwargs)
        if self._failures:
            raise self._failures.pop(0)


def test_id_proof_reads_all_pages() -> None:
    collection = _PagedCollection([f"id-{index}" for index in range(5)])

    assert verify_collection_ids(
        collection,
        (f"id-{index}" for index in range(5)),
        label="测试库",
        page_size=2,
    ) == 5
    assert collection.offsets == [0, 2, 4]


def test_same_count_with_wrong_id_fails_and_invalidates_manifest() -> None:
    invalidated: list[bool] = []

    with pytest.raises(RuntimeError, match="ID|完整性"):
        verify_collection_ids(
            _PagedCollection(["expected-1", "stale"]),
            ["expected-1", "expected-2"],
            label="测试库",
            invalidate=lambda: invalidated.append(True),
        )

    assert invalidated == [True]


@pytest.mark.parametrize("count_value", [True, 1.0, -1])
def test_count_must_be_non_negative_plain_int(count_value) -> None:
    with pytest.raises(RuntimeError, match="count|完整性"):
        verify_collection_ids(
            _CountOverrideCollection(["id-1"], count_value),
            ["id-1"],
            label="测试库",
        )


@pytest.mark.parametrize("page_size", [True, 1.0, 0, -1])
def test_page_size_must_be_positive_plain_int(page_size) -> None:
    with pytest.raises(ValueError, match="page_size"):
        verify_collection_ids(
            _PagedCollection(["id-1"]),
            ["id-1"],
            label="测试库",
            page_size=page_size,
        )


def test_oversized_page_cannot_fake_success_with_duplicate_id() -> None:
    collection = _BrokenPageCollection(["id-1", "id-2"], ["id-1", "id-2", "id-1"])

    with pytest.raises(RuntimeError, match="分页|完整性"):
        verify_collection_ids(collection, ["id-1", "id-2"], label="测试库")


def test_duplicate_inside_page_is_reported_as_failure() -> None:
    collection = _BrokenPageCollection(
        ["id-1", "id-2", "id-3"],
        ["id-1", "id-1", "id-3"],
    )

    with pytest.raises(RuntimeError, match="重复"):
        verify_collection_ids(collection, ["id-1", "id-2", "id-3"], label="测试库")


def test_integrity_error_does_not_echo_raw_id() -> None:
    sensitive_id = "D:/external/private-repo/src/secret.py#0"

    with pytest.raises(RuntimeError) as captured:
        verify_collection_ids(
            _PagedCollection(["expected", sensitive_id]),
            ["expected", "missing"],
            label="测试库",
        )

    assert sensitive_id not in str(captured.value)


@pytest.mark.parametrize("expected_ids", [["id-1", "id-1"], ["id-1", 2]])
def test_expected_ids_must_be_unique_plain_strings(expected_ids) -> None:
    with pytest.raises(RuntimeError, match="manifest|ID"):
        verify_collection_ids(
            _PagedCollection(["id-1"]),
            expected_ids,
            label="测试库",
        )


def test_storage_probe_exception_has_distinct_type_and_invalidates() -> None:
    invalidated: list[bool] = []
    collection = _RaisingCountCollection([])

    with pytest.raises(CollectionProbeUnavailableError, match="完整性探针失败"):
        verify_collection_ids(
            collection,
            [],
            label="测试库",
            invalidate=lambda: invalidated.append(True),
        )

    assert invalidated == [True]


@pytest.mark.parametrize(
    ("error_type", "message"),
    sorted(collection_integrity._TRANSIENT_COMPACTION_ERRORS),
)
def test_delete_精确compaction一次失败后成功且保留manifest(
    monkeypatch,
    tmp_path,
    error_type,
    message,
) -> None:
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text("{}", encoding="utf-8")
    collection = _DeleteSequenceCollection([
        _error(error_type, message),
    ])
    waits: list[float] = []
    monkeypatch.setattr(collection_integrity.time, "sleep", waits.append)

    delete_collection_ids(collection, ["doc.md#0"], manifest_path)

    assert collection.calls == [["doc.md#0"], ["doc.md#0"]]
    assert waits == [_retry_delays(error_type, message)[0]]
    assert manifest_path.exists()


def _error(error_type: str, message: str) -> Exception:
    if error_type == "InvalidArgumentError":
        return _ChromaInvalidArgumentError(message)
    assert error_type == "InternalError"
    return _ChromaInternalError(message)


def _retry_delays(error_type: str, message: str) -> tuple[float, ...]:
    delays = collection_integrity._transient_retry_delays(_error(error_type, message))
    assert delays is not None
    return delays


def test_upsert_精确internal_compaction一次失败后成功(monkeypatch) -> None:
    collection = _UpsertSequenceCollection([
        _ChromaInternalError(
            "Error in compaction: Error getting collection with segments: Failed to get segments",
        ),
    ])
    waits: list[float] = []
    monkeypatch.setattr(collection_integrity.time, "sleep", waits.append)

    upsert_with_transient_compaction_retry(
        collection,
        ["node-1"],
        [[0.1]],
        ["document"],
        [{"kind": "node"}],
    )

    assert len(collection.calls) == 2
    assert waits == [0.5]


@pytest.mark.parametrize(
    ("error_type", "message"),
    [
        ("InvalidArgumentError", "Error in compaction: Error purging logs"),
        (
            "InternalError",
            "Query error: Database error: error returned from database: (code: 522) disk I/O error",
        ),
        (
            "InternalError",
            "Error in compaction: Error reading from hnsw segment reader: "
            "Error reading from sqlite: error returned from database: "
            "(code: 522) disk I/O error",
        ),
    ],
)
def test_upsert_精确长等待一次失败后成功(monkeypatch, error_type, message) -> None:
    collection = _UpsertSequenceCollection([_error(error_type, message)])
    waits: list[float] = []
    monkeypatch.setattr(collection_integrity.time, "sleep", waits.append)

    upsert_with_transient_compaction_retry(
        collection,
        ["node-1"],
        [[0.1]],
        ["document"],
        [{"kind": "node"}],
    )

    assert len(collection.calls) == 2
    assert waits == [2.0]


@pytest.mark.parametrize(
    ("error_type", "message"),
    [
        ("InvalidArgumentError", "Error in compaction: Error purging logs"),
        (
            "InternalError",
            "Query error: Database error: error returned from database: (code: 522) disk I/O error",
        ),
        (
            "InternalError",
            "Error in compaction: Error reading from hnsw segment reader: "
            "Error reading from sqlite: error returned from database: "
            "(code: 522) disk I/O error",
        ),
    ],
)
def test_upsert_精确长等待耗尽后失败关闭(monkeypatch, error_type, message) -> None:
    delays = _retry_delays(error_type, message)
    collection = _UpsertSequenceCollection([
        _error(error_type, message)
        for _ in range(len(delays) + 1)
    ])
    waits: list[float] = []
    monkeypatch.setattr(collection_integrity.time, "sleep", waits.append)

    with pytest.raises(type(_error(error_type, message))):
        upsert_with_transient_compaction_retry(
            collection,
            ["node-1"],
            [[0.1]],
            ["document"],
            [{"kind": "node"}],
        )

    assert len(collection.calls) == len(delays) + 1
    assert waits == list(delays)


@pytest.mark.parametrize(
    "message",
    [
        "Error in compaction: Error getting collection with segments: "
        "Database error: error returned from database: (code: 522) disk I/O error",
        "Query error: Database error: error returned from database: (code: 522) disk I/O error",
        "Error in compaction: Error reading from hnsw segment reader: "
        "Error reading from sqlite: error returned from database: "
        "(code: 522) disk I/O error",
    ],
)
def test_sqlite短读精确签名使用延长但有界的等待(message) -> None:
    assert _retry_delays("InternalError", message) == (2.0, 10.0, 30.0, 60.0, 120.0)


def test_非sqlite短读的长等待策略不被扩大() -> None:
    assert _retry_delays(
        "InvalidArgumentError",
        "Error in compaction: Error purging logs",
    ) == (2.0, 10.0, 30.0)


@pytest.mark.parametrize(
    ("error_type", "message"),
    sorted(collection_integrity._TRANSIENT_COMPACTION_ERRORS),
)
def test_delete_精确compaction耗尽后撤销manifest并失败关闭(
    monkeypatch,
    tmp_path,
    error_type,
    message,
) -> None:
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text("{}", encoding="utf-8")
    collection = _DeleteSequenceCollection([
        _error(error_type, message)
        for _ in range(len(_retry_delays(error_type, message)) + 1)
    ])
    waits: list[float] = []
    monkeypatch.setattr(collection_integrity.time, "sleep", waits.append)

    with pytest.raises(RuntimeError, match="Chroma 删除旧 chunk") as captured:
        delete_collection_ids(collection, ["doc.md#0"], manifest_path)

    assert collection.calls == [["doc.md#0"]] * (len(_retry_delays(error_type, message)) + 1)
    assert waits == list(_retry_delays(error_type, message))
    assert type(captured.value.__cause__).__qualname__ == error_type
    assert not manifest_path.exists()


@pytest.mark.parametrize(
    "failure",
    [
        PermissionError("permission denied"),
        _ChromaInvalidArgumentError("other Chroma error"),
        _ChromaInternalError("other Chroma error"),
        _ChromaInternalError(
            "Query error: Database error: error returned from database: (code: 5) database is locked",
        ),
        _ChromaInvalidArgumentError("Error in compaction: Error purging logs (other)"),
        _ChromaInternalError(
            "Error in compaction: Error reading from hnsw segment reader: "
            "Error reading from sqlite: error returned from database: "
            "(code: 522) disk I/O error (other)",
        ),
        RuntimeError("Error in compaction: Failed to pull logs from the log store"),
    ],
)
def test_delete_非目标错误不重试并撤销manifest(monkeypatch, tmp_path, failure) -> None:
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text("{}", encoding="utf-8")
    collection = _DeleteSequenceCollection([failure])
    waits: list[float] = []
    monkeypatch.setattr(collection_integrity.time, "sleep", waits.append)

    with pytest.raises(RuntimeError, match="Chroma 删除旧 chunk"):
        delete_collection_ids(collection, ["doc.md#0"], manifest_path)

    assert collection.calls == [["doc.md#0"]]
    assert waits == []
    assert not manifest_path.exists()
