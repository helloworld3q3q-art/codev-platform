"""codegraph 结果文本提质（块级去重 / file 沉底 / 零命中盲区警示）—— 纯文本处理。

形状依据（2026-12-03 活体探测，codegraph 1.28.1）：单个 text 项内含 Markdown
`### name (kind)` 分块（标题 + file:line + 签名）；零命中 = `## Search Results (0 found)`；
JSON 类文本项（repo 分隔符/错误）不含 `### ` 块 —— 原样透传（fail-open）。

反馈依据：开发会话 50-commits 复盘 —— 同名重复条目 / 同名 file 节点混排
（useOrderDetailEditor 案例）、"零命中 ≠ 不存在"（saveDialogRow 翻案案例）。
分组保序原则：相关序优先，仅 file 类沉底，不做全 kind 重排（不破坏后端相关性排序）。
"""
from __future__ import annotations

import re

_SPLIT_BLOCK_RE = re.compile(r"(?m)(?=^### )")
_TITLE_RE = re.compile(r"^### (?P<name>.+?) \((?P<kind>[^()]*)\)\s*$")
_NO_HIT_RE = re.compile(r"(?i)(\(0 found\)|no results)")
_CAVEAT_MARK = "零命中 ≠ 不存在"
_CAVEAT = (
    "\n> ⚠️ 零命中 ≠ 不存在：composable `return {}` 成员、局部 const 箭头函数、"
    "Vue SFC 方法暂不入索引（已知盲区），请用字面量检索复核后再下结论。\n"
)
_FILE_KINDS = frozenset({"file", "module", "package"})


def _block_identity(block: str) -> tuple[str, str, str] | None:
    """块身份 = (标题名, kind, 位置行)；解析不出 → None（块不去重不重排）。"""
    lines = block.splitlines()
    if not lines:
        return None
    match = _TITLE_RE.match(lines[0])
    if match is None:
        return None
    location = ""
    for line in lines[1:3]:
        stripped = line.strip()
        if stripped and not stripped.startswith("`"):
            location = stripped
            break
    return (match.group("name"), match.group("kind"), location)


def _is_file_kind(block: str) -> bool:
    identity = _block_identity(block)
    return identity is not None and identity[1].strip().lower() in _FILE_KINDS


def polish_result_text(text: str) -> str:
    """`### ` 块级去重 + file 类沉底；非 Markdown / 解析失败整段原样返回（fail-open）。"""
    if type(text) is not str or "### " not in text:
        return text
    parts = _SPLIT_BLOCK_RE.split(text)
    preamble, blocks = parts[0], parts[1:]
    seen: set[tuple[str, str, str]] = set()
    unique: list[str] = []
    for block in blocks:
        identity = _block_identity(block)
        if identity is not None:
            if identity in seen:
                continue
            seen.add(identity)
        unique.append(block)
    ordered = sorted(unique, key=_is_file_kind)  # 稳定排序：符号保序在前、file 类沉底
    return preamble + "".join(ordered)


def append_no_hit_caveat(text: str) -> str:
    """零命中结果追加索引盲区警示；幂等（重复应用不叠加）；非零命中原样。"""
    if type(text) is not str or _CAVEAT_MARK in text:
        return text
    if _NO_HIT_RE.search(text) is None:
        return text
    return text + _CAVEAT


__all__ = ["append_no_hit_caveat", "polish_result_text"]
