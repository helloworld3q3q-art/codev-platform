"""切块分段组件（单一职责：markdown 文本 -> 结构化段）。

- split_heading_sections：H1-H6 切节并追踪标题路径（供 chunk 上下文注入）
- split_blocks：节内分段 —— 散文段（空行分隔）/ 表格段（连续表格行 = 原子表格块）
- split_table_rows：表格块解构（表头/分隔行/数据行），供超大表行组切分复用表头

本组件只做"分段"，不做尺寸策略（见 chunk_policy.py）；也不含任何项目语义。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*$", re.MULTILINE)
_SEPARATOR_RE = re.compile(r"^\|[\s:\-|]+\|$")


@dataclass(frozen=True, slots=True)
class HeadingSection:
    """一个标题节：文本（含节标题行）+ 从根到本节的标题路径。"""

    text: str
    path: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Block:
    """语义块：散文段（is_table=False）或表格原子块（is_table=True）。"""

    text: str
    is_table: bool


def split_heading_sections(text: str) -> list[HeadingSection]:
    """按 H1-H6 切节；标题路径 = 从 H1 到本节的标题栈（前导无标题文本 path=()）。"""
    matches = list(_HEADING_RE.finditer(text))
    if not matches:
        return [HeadingSection(text=text, path=())] if text.strip() else []
    out: list[HeadingSection] = []
    stack: list[str] = []
    if matches[0].start() > 0:
        head = text[: matches[0].start()].strip()
        if head:
            out.append(HeadingSection(text=head, path=()))
    for i, match in enumerate(matches):
        level = len(match.group(1))
        del stack[level - 1:]
        stack.append(match.group(2).strip())
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        seg = text[match.start():end].strip()
        if seg:
            out.append(HeadingSection(text=seg, path=tuple(stack)))
    return out


def _is_table_row(line: str) -> bool:
    s = line.strip()
    return s.startswith("|") and s.count("|") >= 2


def _is_separator(line: str) -> bool:
    return bool(_SEPARATOR_RE.match(line.strip()))


def split_blocks(section_text: str) -> list[Block]:
    """节内分段：连续表格行聚成一个表格块（表格原子）；散文按空行成段。

    表格与散文即使没有空行分隔也各成块；空行分隔的两张表是两个块（多表不粘连）。
    """
    blocks: list[Block] = []
    prose: list[str] = []
    table: list[str] = []

    def flush_prose() -> None:
        if prose:
            joined = "\n".join(prose)
            for para in re.split(r"\n\s*\n", joined):
                if para.strip():
                    blocks.append(Block(text=para.strip(), is_table=False))
            prose.clear()

    def flush_table() -> None:
        if table:
            blocks.append(Block(text="\n".join(table).strip(), is_table=True))
            table.clear()

    for line in section_text.splitlines():
        if _is_table_row(line):
            flush_prose()
            table.append(line)
        else:
            flush_table()
            prose.append(line)
    flush_table()
    flush_prose()
    return blocks


def split_table_rows(table_text: str) -> tuple[str, str, list[str]]:
    """表格块 -> (表头行, 分隔行, 数据行)；无标准表头结构时首行当表头、其余当数据行。"""
    rows = [line for line in table_text.splitlines() if line.strip()]
    if len(rows) >= 2 and _is_separator(rows[1]):
        return rows[0], rows[1], rows[2:]
    if rows:
        return rows[0], "", rows[1:]
    return "", "", []
