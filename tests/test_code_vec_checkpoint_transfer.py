"""code_vec checkpoint 向量复制回归。"""

from __future__ import annotations

import pytest

from codev_platform.recall.code_vector_checkpoint_transfer import (
    CheckpointVectorTransferError,
    transfer_checkpoint_embeddings,
)


def test_checkpoint向量按请求ID顺序复制并逐批确认() -> None:
    class Source:
        def get(self, *, ids, include):
            assert ids == ["first", "second"]
            assert include == ["embeddings"]
            return {
                "ids": ["second", "first"],
                "embeddings": [[2.0, 2.0], [1.0, 1.0]],
            }

    class Target:
        calls: list[dict] = []

        def upsert(self, **kwargs) -> None:
            self.calls.append(kwargs)

    target = Target()
    committed: list[list[str]] = []
    transfer_checkpoint_embeddings(
        Source(),
        target,
        ["first", "second"],
        text_by_id={"first": "one", "second": "two"},
        meta_by_id={"first": {"line": 1}, "second": {"line": 2}},
        expected_dimension=2,
        on_committed=committed.append,
        batch_size=64,
    )

    assert target.calls == [{
        "ids": ["first", "second"],
        "embeddings": [[1.0, 1.0], [2.0, 2.0]],
        "documents": ["one", "two"],
        "metadatas": [{"line": 1}, {"line": 2}],
    }]
    assert committed == [["first", "second"]]


def test_checkpoint向量缺失时在写入前失败() -> None:
    class Source:
        def get(self, **_kwargs):
            return {"ids": ["first"], "embeddings": [[1.0, 1.0]]}

    class Target:
        def upsert(self, **_kwargs) -> None:
            pytest.fail("不应写入不完整 checkpoint")

    with pytest.raises(CheckpointVectorTransferError, match="ID 与 manifest 不一致"):
        transfer_checkpoint_embeddings(
            Source(),
            Target(),
            ["first", "second"],
            text_by_id={"first": "one", "second": "two"},
            meta_by_id={"first": {}, "second": {}},
            expected_dimension=2,
            on_committed=lambda _ids: None,
            batch_size=64,
        )
