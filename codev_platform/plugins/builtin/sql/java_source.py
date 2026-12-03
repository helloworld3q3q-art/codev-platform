"""SQL 插件内复用的轻量 Java 词法辅助。

这里只处理方法边界、参数和调用括号，不承担 Java 语义解析，也不形成新的解析框架。扫描器仍
各自拥有领域规则；共享这一层只是避免 ORM 与动态 SQL 绑定重复实现易漂移的括号处理。
"""
from __future__ import annotations

import re
from dataclasses import dataclass


_RE_METHOD_DECL = re.compile(
    r"(?m)^[ \t]*(?:public|private|protected)\s+"
    r"(?:(?:abstract|default|final|native|static|strictfp|synchronized)\s+)*"
    r"(?:<[^>{};]+>\s+)?[\w$<>\[\],.?]+\s+"
    r"(?P<name>[A-Za-z_$][\w$]*)\s*\((?P<params>[^;{}]*)\)\s*"
    r"(?:throws\s+[^{]+)?\{",
    re.ASCII,
)
_RE_CALL = re.compile(
    r"\b(?P<callee>[A-Za-z_$][\w$]*(?:\s*\.\s*[A-Za-z_$][\w$]*)*)\s*\(",
    re.ASCII,
)
_RE_ANNOTATION = re.compile(r"@[\w$.]+(?:\s*\([^)]*\))?\s*", re.ASCII)
_RE_PARAM_NAME = re.compile(r"(?P<name>[A-Za-z_$][\w$]*)\s*(?:\[\s*\])?\s*$", re.ASCII)


@dataclass(frozen=True, slots=True)
class JavaMethod:
    name: str
    line: int
    params: tuple[str, ...]
    body: str
    body_offset: int


@dataclass(frozen=True, slots=True)
class JavaCall:
    callee: str
    args: tuple[str, ...]
    offset: int


def _is_escaped(text: str, idx: int) -> bool:
    slashes = 0
    i = idx - 1
    while i >= 0 and text[i] == "\\":
        slashes += 1
        i -= 1
    return slashes % 2 == 1


def mask_java_non_code(text: str) -> str:
    """等长屏蔽字符串和注释，供正则只在 Java 代码区域命中。"""
    chars = list(text)
    quote: str | None = None
    line_comment = False
    block_comment = False
    i = 0
    while i < len(text):
        ch = text[i]
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if line_comment:
            if ch in "\r\n":
                line_comment = False
            else:
                chars[i] = " "
            i += 1
            continue
        if block_comment:
            if ch == "*" and nxt == "/":
                chars[i] = chars[i + 1] = " "
                block_comment = False
                i += 2
            else:
                if ch not in "\r\n":
                    chars[i] = " "
                i += 1
            continue
        if quote is not None:
            if ch not in "\r\n":
                chars[i] = " "
            if ch == quote and not _is_escaped(text, i):
                quote = None
            i += 1
            continue
        if ch == "/" and nxt == "/":
            chars[i] = chars[i + 1] = " "
            line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            chars[i] = chars[i + 1] = " "
            block_comment = True
            i += 2
            continue
        if ch in ('"', "'"):
            chars[i] = " "
            quote = ch
        i += 1
    return "".join(chars)


def matching_pair(text: str, open_idx: int, open_ch: str, close_ch: str) -> int:
    """返回匹配闭符号位置；忽略字符串和 Java 注释中的符号。"""
    depth = 0
    quote: str | None = None
    line_comment = False
    block_comment = False
    i = open_idx
    while i < len(text):
        ch = text[i]
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if line_comment:
            if ch in "\r\n":
                line_comment = False
            i += 1
            continue
        if block_comment:
            if ch == "*" and nxt == "/":
                block_comment = False
                i += 2
            else:
                i += 1
            continue
        if quote is not None:
            if ch == quote and not _is_escaped(text, i):
                quote = None
            i += 1
            continue
        if ch == "/" and nxt == "/":
            line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            block_comment = True
            i += 2
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return len(text)


def split_top_level_args(args: str, *, track_angles: bool = False) -> list[str]:
    """按顶层逗号拆参数；声明参数可额外跟踪泛型尖括号。"""
    parts: list[str] = []
    start = 0
    depth = 0
    angle_depth = 0
    quote: str | None = None
    for i, ch in enumerate(args):
        if quote is not None:
            if ch == quote and not _is_escaped(args, i):
                quote = None
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch in "({[":
            depth += 1
        elif ch in ")}]" and depth > 0:
            depth -= 1
        elif track_angles and ch == "<":
            angle_depth += 1
        elif track_angles and ch == ">" and angle_depth > 0:
            angle_depth -= 1
        elif ch == "," and depth == 0 and angle_depth == 0:
            parts.append(args[start:i].strip())
            start = i + 1
    tail = args[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _parameter_names(params: str) -> tuple[str, ...]:
    names: list[str] = []
    for raw in split_top_level_args(params, track_angles=True):
        cleaned = _RE_ANNOTATION.sub("", raw)
        cleaned = re.sub(r"\bfinal\s+", "", cleaned, flags=re.ASCII)
        match = _RE_PARAM_NAME.search(cleaned)
        if match:
            names.append(match.group("name"))
    return tuple(names)


def iter_java_methods(src: str) -> list[JavaMethod]:
    methods: list[JavaMethod] = []
    masked = mask_java_non_code(src)
    for match in _RE_METHOD_DECL.finditer(masked):
        open_idx = src.find("{", match.end() - 1)
        if open_idx < 0:
            continue
        close_idx = matching_pair(src, open_idx, "{", "}")
        if close_idx >= len(src):
            continue
        methods.append(
            JavaMethod(
                name=match.group("name"),
                line=src.count("\n", 0, match.start()) + 1,
                params=_parameter_names(match.group("params")),
                body=src[open_idx + 1:close_idx],
                body_offset=open_idx + 1,
            )
        )
    return methods


def iter_java_calls(text: str) -> list[JavaCall]:
    calls: list[JavaCall] = []
    for match in _RE_CALL.finditer(mask_java_non_code(text)):
        open_idx = match.end() - 1
        close_idx = matching_pair(text, open_idx, "(", ")")
        if close_idx >= len(text):
            continue
        callee = re.sub(r"\s+", "", match.group("callee"))
        calls.append(
            JavaCall(
                callee=callee,
                args=tuple(split_top_level_args(text[open_idx + 1:close_idx])),
                offset=match.start(),
            )
        )
    return calls
