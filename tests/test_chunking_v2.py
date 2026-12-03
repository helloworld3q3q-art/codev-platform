"""切块 v2 行为对照测试（chunk_blocks + chunk_policy + chunking 门面）。

核心保证：
- 2026-05-23 基线回归断言：未超硬上限的节整块直出（含多表小节，用户决策 A）；
- 超大节才进入装配机制：表格原子 / 行组切分表头重复 / 硬切重叠 / 章节路径注入；
- 无标题文本优雅降级（与 test_chroma_doctypes 同语义）；
- ChunkPolicy 可插拔。
"""
from __future__ import annotations

from codev_platform.chroma.chunk_blocks import split_table_rows
from codev_platform.chroma.chunk_policy import hard_split
from codev_platform.chroma.chunking import CHUNK_HARD_MAX, chunk_text

TABLE_HEADER = "| 校验项 | 规则 | 表字段 |"
TABLE_SEP = "| --- | --- | --- |"


def _table_rows(n: int, width: int = 40) -> list[str]:
    return [f"| 行{i:02d} | {'x' * width} | 字段{i} |" for i in range(n)]


def _prose(n: int) -> str:
    return "段" * n


# ---------- 2026-05-23 基线（整块直出） ----------

def test_small_section_kept_whole_5_23_baseline():
    # 1400 字符的双段节:旧语义整节单块,不得按 target=1000 裂开
    body = f"{_prose(700)}\n\n{_prose(700)}"
    assert len(body) < CHUNK_HARD_MAX
    chunks = chunk_text(body)
    assert chunks == [body]


def test_small_multi_table_section_kept_whole_decision_a():
    # 用户决策 A:未超硬上限的多表小节保持整块(与 5-23 "不拆散"一致)
    tables = "\n\n".join(
        "\n".join([TABLE_HEADER, TABLE_SEP, *_table_rows(6)])
        for _ in range(3)
    )
    section = f"## 表集\n\n{tables}"
    assert len(section) <= 1400
    chunks = chunk_text(section)
    assert len(chunks) == 1
    assert chunks[0].count(TABLE_HEADER) == 3


def test_plain_text_graceful_no_prefix():
    txt = f"{_prose(100)}\n\n{_prose(100)}"
    chunks = chunk_text(txt)
    assert chunks == [txt]  # 无标题 = 无【章节】前缀、零改写


# ---------- 章节路径注入 ----------

def test_heading_path_injected_with_full_path():
    doc = "# 模块A\n\n引言\n\n## 5.2.6 维护页\n\n正文内容。\n"
    chunks = chunk_text(doc)
    assert any(c.startswith("【章节】模块A / 5.2.6 维护页") for c in chunks)
    assert any(c.startswith("【章节】模块A") and "引言" in c for c in chunks)


def test_context_prefix_counts_into_budget():
    # 前缀计入预算:加前缀后超硬上限的节应进入装配,而不是整块超限
    title = "## T"
    body_over = f"{title}\n{'y' * 1500}"     # 1505 > content_hard(1500-前缀)
    body_ok = f"{title}\n{'y' * 1400}"       # 1405 <= content_hard
    assert len(chunk_text(body_over)) >= 2
    assert len(chunk_text(body_ok)) == 1


def test_h4_to_h6_start_new_sections():
    # 回归:chunk 尾部不得混入下节 H6 标题 + 悬空半句(实测 chunk#211 缺陷)
    doc = "## P\n\n" + _prose(200) + "\n\n###### 5.2.6.2.7 维护页-锁单\n\n**系统校验**：锁定后只读。"
    chunks = chunk_text(doc)
    assert len(chunks) == 2
    assert "维护页-锁单" not in chunks[0]
    assert "5.2.6.2.7" in chunks[1] and "系统校验" in chunks[1]


# ---------- 超大节装配机制 ----------

def test_oversized_table_rowgroups_repeat_header_and_keep_rows():
    rows = _table_rows(40, width=60)  # 整表 ~3000 字符,超硬上限
    section = "## 大表\n\n" + "\n".join([TABLE_HEADER, TABLE_SEP, *rows])
    chunks = chunk_text(section)
    assert len(chunks) >= 2
    for chunk in chunks:
        assert chunk.count(TABLE_HEADER) == 1        # 表头重复而非拼接
        assert chunk.count(TABLE_SEP) == 1
    # 每个数据行完整出现在恰好一个 chunk(行永不劈断)
    for row in rows:
        hits = sum(1 for c in chunks if row in c)
        assert hits == 1, f"row split or duplicated: {row[:20]}"


def test_monster_single_row_stays_atomic():
    row = f"| 巨行 | {'z' * 2000} | f |"
    section = f"## 表\n\n{TABLE_HEADER}\n{TABLE_SEP}\n{row}"
    chunks = chunk_text(section)
    assert any(row in c for c in chunks)  # 单行巨表保持整行原子


def test_oversized_section_table_not_glued_to_prose():
    table = "\n".join([TABLE_HEADER, TABLE_SEP, *_table_rows(10, 60)])
    section = f"## 混排\n\n{_prose(500)}\n\n{table}\n\n{_prose(500)}"
    chunks = chunk_text(section)
    table_chunks = [c for c in chunks if TABLE_HEADER in c]
    assert len(table_chunks) == 1                   # 表格独立成块
    assert _prose(500) not in table_chunks[0]       # 与散文零粘连


def test_hard_split_overlap_window():
    para = "p" * 3500
    chunks = chunk_text(f"## X\n\n{para}")
    body_chunks = [c.replace("【章节】X\n\n", "") for c in chunks]
    assert len(body_chunks) == 3
    assert body_chunks[0][-150:] == body_chunks[1][:150]  # 150 字符重叠窗口
    assert body_chunks[1][-150:] == body_chunks[2][:150]


# ---------- 组件单元断言 + 可插拔 ----------

def test_hard_split_overlap_guards():
    # overlap 超大收敛为 size-1（步长 1 的重叠窗）；正常 overlap 产生交叠续块；短文本单块
    assert hard_split("abcdef", 4, overlap=99) == ["abcd", "bcde", "cdef"]
    assert hard_split("abcdefghij", 4, overlap=2) == ["abcd", "cdef", "efgh", "ghij"]
    assert hard_split("abc", 4, overlap=0) == ["abc"]


def test_split_table_rows_structure():
    text = "\n".join([TABLE_HEADER, TABLE_SEP, "| a | b | c |"])
    header, sep, rows = split_table_rows(text)
    assert (header, sep, rows) == (TABLE_HEADER, TABLE_SEP, ["| a | b | c |"])


def test_policy_is_pluggable():
    class FixedPolicy:
        def assemble(self, section, blocks, *, target_max, hard_max):
            return ["X"]

    assert chunk_text("# 任意\n正文", policy=FixedPolicy()) == ["X"]
    assert chunk_text("# 任意\n正文") != ["X"]  # 默认策略独立于注入策略
