"""成块策略组件（单一职责：标题节 -> 最终 chunk 文本）。

ChunkPolicy 是本模块的可插拔缝（Strategy）：替换实现即可改变切块语义，
chunking.py 门面与上层调用方零改动。

DefaultChunkPolicy 的装配规则（两级分层）：
1. **整块直出**（2026-05-23 基线）：节内容 + 章节前缀未超硬上限 -> 原样单块输出，
   零改写零拆散（表格/规则块保持完整；多表小节按用户决策保持整块）。
2. **装配机制**（仅超大节进入）：段落贪心合并至 target；表格块单独成 chunk
   （表格原子，永不与散文粘连）；超大表按行组切分并重复表头/分隔行（数据行永不劈断）；
   超大段硬切并保留 overlap 重叠窗口。

章节路径注入（【章节】前缀）：无路径 = 原样输出（优雅降级）；前缀长度计入尺寸预算。
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Protocol

from codev_platform.chroma.chunk_blocks import Block, HeadingSection, split_table_rows

CONTEXT_PREFIX = "【章节】"


class ChunkPolicy(Protocol):
    """可插拔成块策略接口。"""

    def assemble(
        self,
        section: HeadingSection,
        blocks: Sequence[Block],
        *,
        target_max: int,
        hard_max: int,
    ) -> list[str]:
        """把一个标题节装配成 chunk 文本列表（含上下文前缀）。"""
        ...


def hard_split(text: str, size: int, overlap: int = 0) -> list[str]:
    """固定窗口切分；overlap 收敛到 [0, size-1]，超出即退化为无重叠。"""
    step = size - max(0, min(overlap, size - 1))
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        out.append(text[i : i + size])
        if i + size >= n:
            break
        i += step
    return out


_HEADING_ONLY_RE = re.compile(r"^#{1,6}[ \t]+\S.*$")


def _is_heading_only(text: str) -> bool:
    """单行标题块（= 节自带标题行）：装配机制中丢弃 —— 语义已由章节前缀承载。"""
    return "\n" not in text and bool(_HEADING_ONLY_RE.match(text.strip()))


def _context_line(heading_path: tuple[str, ...]) -> str:
    return f"{CONTEXT_PREFIX}{' / '.join(heading_path)}" if heading_path else ""


def _finalize(ctx: str, body: str) -> str:
    return f"{ctx}\n\n{body}" if ctx else body


class DefaultChunkPolicy:
    """默认装配策略（见模块 docstring 的两级分层规则）。"""

    def __init__(self, *, overlap: int = 150) -> None:
        self.overlap = overlap

    def assemble(
        self,
        section: HeadingSection,
        blocks: Sequence[Block],
        *,
        target_max: int,
        hard_max: int,
    ) -> list[str]:
        ctx = _context_line(section.path)
        ctx_len = len(ctx) + 2 if ctx else 0  # 前缀行 + 空行，计入尺寸预算
        content_hard = max(200, hard_max - ctx_len)
        content_target = max(200, target_max - ctx_len)

        # 第 1 级：整块直出（2026-05-23 基线，零改写保真）
        body = section.text.strip()
        if body and len(body) <= content_hard:
            return [_finalize(ctx, body)]

        # 第 2 级：超大节进入装配机制
        out: list[str] = []
        buf: list[str] = []
        buf_len = 0

        def flush() -> None:
            nonlocal buf_len
            if buf:
                out.append(_finalize(ctx, "\n\n".join(buf)))
                buf.clear()
                buf_len = 0

        for block in blocks:
            if _is_heading_only(block.text):
                continue  # 节标题行不单独成块（章节前缀已承载）
            if block.is_table:
                flush()
                out.extend(self._table_chunks(ctx, block.text, content_hard))
                continue
            para = block.text
            if len(para) > content_hard:
                flush()
                parts = hard_split(para, content_hard, self.overlap)
                out.extend(_finalize(ctx, part) for part in parts)
                continue
            add = len(para) + (2 if buf else 0)
            if buf and buf_len + add > content_target:
                flush()
                add = len(para)
            buf.append(para)
            buf_len += add
        flush()
        return out

    def _table_chunks(self, ctx: str, table_text: str, content_hard: int) -> list[str]:
        if len(table_text) <= content_hard:
            return [_finalize(ctx, table_text)]
        header, sep, rows = split_table_rows(table_text)
        head_part = "\n".join(x for x in (header, sep) if x)
        overhead = len(head_part) + 1
        row_groups: list[str] = []
        cur: list[str] = []
        cur_len = 0
        for row in rows:
            add = len(row) + 1
            if cur and cur_len + add + overhead > content_hard:
                row_groups.append("\n".join(cur))
                cur, cur_len = [], 0
            cur.append(row)
            cur_len += add
        if cur:
            row_groups.append("\n".join(cur))
        if not row_groups:
            return [_finalize(ctx, table_text)]
        out = []
        for group in row_groups:
            body = f"{head_part}\n{group}" if head_part else group
            out.append(_finalize(ctx, body))
        return out


DEFAULT_POLICY = DefaultChunkPolicy()
