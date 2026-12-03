"""search_docs 过滤向量 ID 不一致时的窄化 BM25 降级。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from codev_platform.chroma import _tools


_ChromaInternalError = type(
    "InternalError",
    (Exception,),
    {"__module__": "chromadb.errors"},
)


class _FailingCollection:
    def __init__(self, failure: Exception) -> None:
        self.failure = failure
        self.queries: list[dict] = []

    def query(self, **kwargs):
        self.queries.append(kwargs)
        raise self.failure


class _Bm25:
    def __init__(self, *, hits: bool = True) -> None:
        self.searches: list[tuple[str, int, dict | None]] = []
        self.hits = hits

    def ready(self) -> bool:
        return True

    def search(self, query: str, n: int, where: dict | None):
        self.searches.append((query, n, where))
        if not self.hits:
            return []
        return [
            (
                "doc-1",
                3.0,
                "技术债清理记录",
                {
                    "file": "docs/plans/debt.md",
                    "category": "dev_log",
                    "module": "platform",
                    "chunk_index": 0,
                },
            )
        ]


def _run_search(monkeypatch, failure: Exception, args: dict, bm25=None):
    collection = _FailingCollection(failure)
    state = SimpleNamespace(
        collection=collection,
        bm25_index=bm25,
        init_error=None,
        last_request_at=None,
        active_collection_name="demo__platform_docs",
    )
    recall_events: list[dict] = []

    async def immediate(operation):
        return operation()

    monkeypatch.setattr(_tools, "_ensure_project", lambda _pid: state)
    monkeypatch.setattr(_tools, "_gpu_call", immediate)
    monkeypatch.setattr(_tools, "_get_gpu_sem", lambda: asyncio.Semaphore(1))
    monkeypatch.setattr(_tools, "_encode_query", lambda _query: [0.1])
    monkeypatch.setattr(_tools, "RERANKER_ENABLED", False)
    monkeypatch.setattr(_tools, "_flog", lambda _message: None)
    monkeypatch.setattr(_tools, "_log_recall", recall_events.append)

    token = _tools._current_project_id.set("demo")
    try:
        content = asyncio.run(_tools.call_tool("search_docs", args))
    finally:
        _tools._current_project_id.reset(token)
    return content, collection, recall_events


def test_filtered_vector_id_divergence_降级到既有bm25(monkeypatch) -> None:
    bm25 = _Bm25()
    content, collection, recall_events = _run_search(
        monkeypatch,
        _ChromaInternalError(
            "Error executing plan: Internal error: Error finding id private-id"
        ),
        {"query": "待优化 技术债", "module": "platform", "k": 5},
        bm25,
    )

    results = json.loads(content[0].text)
    assert results == [
        {
            "file": "docs/plans/debt.md",
            "category": "dev_log",
            "module": "platform",
            "chunk_index": 0,
            "distance": None,
            "chunk": "技术债清理记录",
        }
    ]
    diagnostic = json.loads(content[1].text)
    assert diagnostic["code"] == "vector_index_degraded"
    assert diagnostic["retrieval_mode"] == "bm25_fallback"
    assert diagnostic["requested_filters"] == {
        "category": "all",
        "module": "platform",
    }
    assert "private-id" not in content[1].text
    assert len(collection.queries) == 1, "已识别的 ID divergence 不应重复无效向量查询"
    assert collection.queries[0]["where"] == {"module": "platform"}
    assert bm25.searches == [
        ("待优化 技术债", _tools.BM25_TOP_K, {"module": "platform"})
    ]
    assert len(recall_events) == 1
    assert recall_events[0]["diagnostic"] == "vector_index_degraded"
    assert recall_events[0]["retrieval_mode"] == "bm25_fallback"


def test_filtered_vector_id_divergence_无bm25命中不误报filter_miss(monkeypatch) -> None:
    content, collection, recall_events = _run_search(
        monkeypatch,
        _ChromaInternalError(
            "Error executing plan: Internal error: Error finding id private-id"
        ),
        {"query": "完全无词法命中", "category": "dev_log"},
        _Bm25(hits=False),
    )

    assert json.loads(content[0].text) == []
    diagnostic = json.loads(content[1].text)
    assert diagnostic["code"] == "vector_index_degraded"
    assert diagnostic["retrieval_mode"] == "unavailable"
    assert len(collection.queries) == 1
    assert recall_events[0]["diagnostic"] == "vector_index_degraded"
    assert recall_events[0]["retrieval_mode"] == "unavailable"


def test_健康向量与bm25仍按既有rrf融合(monkeypatch) -> None:
    def fuse(vector_ids, bm25_ids, *, k_const):
        assert vector_ids == ["vector-only", "shared"]
        assert bm25_ids == ["bm25-only", "shared"]
        assert k_const == _tools.RRF_K_CONST
        return [("shared", 3.0), ("vector-only", 2.0), ("bm25-only", 1.0)]

    monkeypatch.setattr(_tools, "rrf_fuse", fuse)
    ids, docs, metas, dists = _tools._merge_bm25_results(
        ["vector-only", "shared"],
        ["向量独有", "共同命中（向量）"],
        [{"source": "vector-only"}, {"source": "shared-vector"}],
        [0.1, 0.2],
        [
            ("bm25-only", 3.0, "BM25 独有", {"source": "bm25-only"}),
            ("shared", 2.0, "共同命中（BM25）", {"source": "shared-bm25"}),
        ],
        n_candidates=3,
        vector_degraded=False,
    )

    assert ids == ["shared", "vector-only", "bm25-only"]
    assert docs == ["共同命中（向量）", "向量独有", "BM25 独有"]
    assert metas == [
        {"source": "shared-vector"},
        {"source": "vector-only"},
        {"source": "bm25-only"},
    ]
    assert dists == [0.2, 0.1, None]


def test_unfiltered_vector_id_divergence_保持失败关闭(monkeypatch) -> None:
    content, collection, recall_events = _run_search(
        monkeypatch,
        _ChromaInternalError(
            "Error executing plan: Internal error: Error finding id private-id"
        ),
        {"query": "待优化 技术债"},
        _Bm25(),
    )

    payload = json.loads(content[0].text)
    assert payload["code"] == "internal"
    assert len(collection.queries) == 2, "非过滤查询保留既有刷新一次语义"
    assert recall_events == []


def test_filtered_non_target_error_保持失败关闭(monkeypatch) -> None:
    content, collection, recall_events = _run_search(
        monkeypatch,
        _ChromaInternalError("other Chroma error"),
        {"query": "待优化 技术债", "module": "platform"},
        _Bm25(),
    )

    payload = json.loads(content[0].text)
    assert payload["code"] == "internal"
    assert "other Chroma error" in payload["error"]
    assert len(collection.queries) == 2
    assert recall_events == []
