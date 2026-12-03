"""文档 chunk 门面（markdown -> chunks）。

组件化实现：
- chunk_blocks.py —— 分段组件（H1-H6 标题节 + 标题路径 / 段落 / 表格原子块）
- chunk_policy.py —— 成块策略（ChunkPolicy Strategy，可插拔；默认见 DefaultChunkPolicy）

调用方签名不变：`chunk_text(markdown_text) -> list[str]`（`policy` 为新增 keyword-only 注入点）。

切块语义（manifest v3）：
1. heading：H1-H6 切节并追踪标题路径 -> chunk 前置【章节】上下文（无标题文本原样，优雅降级）
2. block：段落 / 表格（连续表格行 = 原子块；多表不粘连）
3. policy：段落贪心合并 <= target；整表保护（2026-05-23 基线泛化）；超大表按行组切分并
   重复表头/分隔行（数据行永不劈断）；超大段硬切 + 重叠窗口。
"""
from __future__ import annotations

from pathlib import Path

from codev_platform.chroma.chunk_blocks import split_blocks, split_heading_sections
from codev_platform.chroma.chunk_policy import DEFAULT_POLICY, ChunkPolicy

# 目标块 ~1000 字符、硬上限 1500（2026-05-23 调优：让 reranker 拿到完整证据块，
# 适配"事故 + PR 复盘"检索场景）。
CHUNK_TARGET_MAX = 1000
CHUNK_HARD_MAX = 1500


def chunk_text(
    text: str,
    target_max: int = CHUNK_TARGET_MAX,
    hard_max: int = CHUNK_HARD_MAX,
    *,
    policy: ChunkPolicy | None = None,
) -> list[str]:
    """markdown 全文 -> chunk 列表；policy 传入任意 ChunkPolicy 实现可整体替换切块语义。"""
    active_policy = policy or DEFAULT_POLICY
    out: list[str] = []
    for section in split_heading_sections(text):
        out.extend(
            active_policy.assemble(
                section,
                split_blocks(section.text),
                target_max=target_max,
                hard_max=hard_max,
            )
        )
    return [c for c in (s.strip() for s in out) if c]


def file_sha256(path: Path) -> str:
    """文件内容 SHA256（供 manifest 增量比对）。"""
    import hashlib
    h = hashlib.sha256()
    with path.open("rb") as f:
        for blk in iter(lambda: f.read(65536), b""):
            h.update(blk)
    return h.hexdigest()
