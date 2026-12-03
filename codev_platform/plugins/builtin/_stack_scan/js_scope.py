"""JS/TS 函数作用域符号引擎（通用、框架无关）—— 词法块解析 v1，Strategy 可换 AST 后端。

盲区背景（2026-12-03 复盘定案）：codegraph 只收导出符号/类方法，函数体作用域符号全不入图 ——
composable `return {}` 成员（saveDialogRow/deleteRow）、SFC `<script setup>` 局部函数
（handleSave）、hooks 闭包，三个表面一个抽象缺陷。本引擎是**通用层**：输入 JS/TS 源文本
+ 根作用域名，输出符号表 + 调用点表；不认框架、不依赖 graph.schema（可独立测试与复用）。

设计（模块化/SRP/Strategy）：
- `ScopeParser` 协议 = 解析后端演进点（词法 v1 → AST 二期无痛替换、prov 升级 ast）；
- 词法实现：掩码（注释/字符串/模板，保行号）→ 花括号配对建命名作用域链（匿名块透明）→
  声明/调用抽取，**每处声明/调用归属最深包含作用域**（嵌套不重复归属）；
- 作用域路径即词法包含关系（`useX::inner` 前缀匹配 `useX`）—— 调用可见性解析由此判定；
- fail-open：任何解析异常 → 空表返回（宁缺毋滥，不产坏数据）。

一期已知边界（有意为之）：对象简写方法 `return { foo() {} }` 不收；`return { alias: local }`
别名暴露不建映射（local 本身已收）；模板字符串整体掩码（`${}` 内不抽）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

_MAX_HEADER_LOOKBEHIND_CHARS = 400

_DECL_ARROW_RE = re.compile(
    r"(?m)^[ \t]*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*"
    r"(?:async\s*)?(?:<[^<>]*>\s*)?"
    r"(?:function\b|\([^()]*\)\s*(?::\s*[^;{}=]*?)?\s*=>|[A-Za-z_$][\w$]*\s*=>)"
)
_DECL_FUNCTION_RE = re.compile(
    r"(?m)^[ \t]*(?:export\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\("
)
_DECL_MEMBER_RE = re.compile(
    r"([A-Za-z_$][\w$]*)\s*:\s*(?:async\s*)?(?:function\b|\([^()]*\)\s*=>)"
)
_CALL_RE = re.compile(r"([A-Za-z_$][\w$]*)\s*\(")
_CALL_KEYWORDS = frozenset({
    "if", "for", "while", "switch", "catch", "return", "typeof", "instanceof", "await",
    "new", "function", "yield", "throw", "do", "else", "in", "of", "delete", "void",
    "super", "case", "try", "with", "import", "export", "let", "const", "var", "as",
    "from", "require", "console",
})
_SCOPE_HEADER_FUNCTION_RE = re.compile(
    r"(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\([^()]*\)\s*$"
)
_SCOPE_HEADER_ARROW_RE = re.compile(
    r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:<[^<>]*>\s*)?"
    r"(?:\([^()]*\)|[A-Za-z_$][\w$]*)\s*(?::\s*[^;{}=]*?)?\s*=>\s*$"
)
_SCOPE_HEADER_METHOD_RE = re.compile(r"([A-Za-z_$][\w$]*)\s*\([^()]*\)\s*$")
_SCOPE_HEADER_RES = (
    _SCOPE_HEADER_FUNCTION_RE,
    _SCOPE_HEADER_ARROW_RE,
    _SCOPE_HEADER_METHOD_RE,
)
_IDENT_RE = re.compile(r"[A-Za-z_$][\w$]*\Z")


@dataclass(frozen=True, slots=True)
class LocalSymbol:
    """函数作用域符号：name 归属 scope_path（命名作用域链），line 相对喂入文本（1-based）。"""

    name: str
    scope_path: str
    kind: str  # function（函数值声明/函数声明）/ method（对象成员）
    line: int


@dataclass(frozen=True, slots=True)
class CallSite:
    """调用点：scope_path（最深归属）内调用 callee（可见性解析见 scan 层）。"""

    scope_path: str
    callee: str
    line: int


@runtime_checkable
class ScopeParser(Protocol):
    """解析后端 Strategy：词法 v1 / AST 二期共用此接口。"""

    def parse(self, text: str, root_scope: str) -> tuple[list[LocalSymbol], list[CallSite]]: ...


def _mask_literals(text: str) -> str:
    """注释/字符串/模板字符串内容替换为空格（保换行与长度），消除伪花括号/伪声明。"""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            while i < n and text[i] != "\n":
                out[i] = " "
                i += 1
        elif ch == "/" and nxt == "*":
            out[i] = out[i + 1] = " "
            i += 2
            while i < n and not (text[i] == "*" and i + 1 < n and text[i + 1] == "/"):
                if text[i] != "\n":
                    out[i] = " "
                i += 1
            if i < n:
                out[i] = " "
                if i + 1 < n:
                    out[i + 1] = " "
                    i += 2
        elif ch in ("'", '"', "`"):
            quote = ch
            out[i] = " "
            i += 1
            while i < n and text[i] != quote:
                if text[i] == "\\" and i + 1 < n:
                    out[i] = " "
                    if text[i + 1] != "\n":
                        out[i + 1] = " "
                    i += 2
                    continue
                if text[i] != "\n":
                    out[i] = " "
                i += 1
            if i < n:
                out[i] = " "
                i += 1
        else:
            i += 1
    return "".join(out)


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _scope_name_at(masked: str, brace_pos: int) -> str:
    """从 `{` 向前取有限窗口识别作用域名（function / 箭头赋值 / 方法简写）；无名 → ""。"""
    start = max(0, brace_pos - _MAX_HEADER_LOOKBEHIND_CHARS)
    window = masked[start:brace_pos].rstrip()
    for pattern in _SCOPE_HEADER_RES:
        match = pattern.search(window)
        if match and match.end() == len(window):
            name = match.group(1)
            if name not in _CALL_KEYWORDS and _IDENT_RE.match(name):
                return name
    return ""


class LexicalScopeParser:
    """词法 v1：掩码 + 花括号配对命名作用域 + 声明/调用正则；归属 = 最深包含作用域。"""

    def parse(self, text: str, root_scope: str) -> tuple[list[LocalSymbol], list[CallSite]]:
        try:
            return self._parse(text, root_scope)
        except Exception:  # noqa: BLE001 - fail-open：坏输入宁可空表
            return [], []

    def _parse(self, text: str, root_scope: str) -> tuple[list[LocalSymbol], list[CallSite]]:
        masked = _mask_literals(text)
        spans = self._named_scope_spans(masked, root_scope)

        def deepest_scope(pos: int) -> str:
            best, best_len = root_scope, -1
            for start, end, path in spans:
                if start <= pos < end and len(path) > best_len:
                    best, best_len = path, len(path)
            return best

        symbols: list[LocalSymbol] = []
        for kind, pattern in (
            ("function", _DECL_ARROW_RE),
            ("function", _DECL_FUNCTION_RE),
            ("method", _DECL_MEMBER_RE),
        ):
            for match in pattern.finditer(masked):
                name = match.group(1)
                if name in _CALL_KEYWORDS:
                    continue
                symbols.append(LocalSymbol(
                    name=name,
                    scope_path=deepest_scope(match.start(1)),
                    kind=kind,
                    line=_line_of(masked, match.start(1)),
                ))
        calls: list[CallSite] = []
        for match in _CALL_RE.finditer(masked):
            callee = match.group(1)
            if callee in _CALL_KEYWORDS:
                continue
            calls.append(CallSite(
                scope_path=deepest_scope(match.start(1)),
                callee=callee,
                line=_line_of(masked, match.start(1)),
            ))
        return symbols, calls

    @staticmethod
    def _named_scope_spans(masked: str, root_scope: str) -> list[tuple[int, int, str]]:
        """花括号配对 → 命名作用域区间 (start, end, path)；匿名块透明折叠进最近命名祖先。"""
        spans: list[tuple[int, int, str]] = [(0, len(masked), root_scope)]
        stack: list[tuple[int, str]] = []  # (open_pos, parent_path)
        current_path = root_scope
        for i, ch in enumerate(masked):
            if ch == "{":
                name = _scope_name_at(masked, i)
                stack.append((i, current_path))
                if name:
                    current_path = f"{current_path}::{name}"
                    spans.append((i + 1, len(masked), current_path))
            elif ch == "}" and stack:
                open_pos, parent_path = stack.pop()
                for idx in range(len(spans) - 1, -1, -1):
                    if spans[idx][0] == open_pos + 1 and spans[idx][2] == current_path:
                        spans[idx] = (spans[idx][0], i, spans[idx][2])
                        break
                current_path = parent_path
        return spans


__all__ = [
    "CallSite",
    "LexicalScopeParser",
    "LocalSymbol",
    "ScopeParser",
]
