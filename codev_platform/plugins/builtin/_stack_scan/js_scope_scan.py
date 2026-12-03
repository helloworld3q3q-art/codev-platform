"""JS/TS 作用域符号仓扫描：框架薄适配（vue 块提取 / 纯 ts 直喂）+ Graph 映射。

职责边界（SRP/低耦合）：解析在通用引擎 `js_scope.py`（零 schema 依赖）；本层只做
**框架块提取与作用域命名**（Template Method：提取→解析→命名→映射）、id 去歧义、调用边
可见性解析、有界截断。id 三段去歧义 `<pid>:code_function:<relpath>::<scope链>::<name>`
（同名互不污染 —— 2026-12-03 复盘核心教训，模型层解决而非查询层）。

调用边语义（一期）：同文件内按**词法可见性**解析（调用方作用域链前缀匹配声明作用域链，
同名取最近祖先）；歧义/外部/根级调用不产边（宁缺毋滥）；跨文件二期走 call_resolvers
registry 模式。vue 块内行号映射回 .vue 文件行（带偏移）。
"""
from __future__ import annotations

import re
from pathlib import Path

from codev_platform.graph.schema import EdgeKind, GraphEdge, GraphNode, NodeKind

from ._common import _iter_files, _rel, logger
from .js_scope import CallSite, LexicalScopeParser, LocalSymbol
from .page_classification import is_test_source

_MAX_SYMBOLS_PER_REPO = 50_000
_VUE_SCRIPT_RE = re.compile(r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>", re.S | re.I)
_SOURCE_SUFFIXES = (".ts", ".js", ".tsx", ".jsx", ".vue")
_SKIP_FILE_NAMES = frozenset({"typings.d.ts"})
# 与 frontend_deps._NON_SRC_DIRS 同款（产物/静态目录不入符号图；2026-12-03 实测
# smart56-vue/assets 编译产物混入命中，minified 作用域名成噪音）
_NON_SRC_DIRS = frozenset({"static", "public", "dist", "build", "assets", "unpackage"})
_ROOT_SCOPES = ("setup", "script", "<module>")


def js_scope_detect(repo: Path) -> bool:
    """通用探测：仓内有任一 JS/TS/Vue 源文件即适用 —— **不绑框架**（通用性硬要求）。"""
    for _ in _iter_files(repo, _SOURCE_SUFFIXES):
        return True
    return False


def _vue_script_blocks(text: str) -> list[tuple[str, str, int]]:
    """vue 框架适配：抠 `<script setup>/<script>` 块 → (根作用域名, 文本, 行偏移)。"""
    blocks: list[tuple[str, str, int]] = []
    for match in _VUE_SCRIPT_RE.finditer(text):
        attrs = (match.group("attrs") or "").lower()
        scope = "setup" if "setup" in attrs else "script"
        offset = text.count("\n", 0, match.start("body"))
        blocks.append((scope, match.group("body"), offset))
    return blocks


def _symbol_id(project_id: str, rel: str, scope_path: str, name: str) -> str:
    return f"{project_id}:code_function:{rel}::{scope_path}::{name}"


def _owner_node_id(
    symbol_index: dict[tuple[str, str], str], root_scope: str, scope_path: str
) -> str | None:
    """作用域的属主符号（声明它的那个函数）；根级作用域无属主 → None（根级调用不产边）。"""
    if scope_path == root_scope or "::" not in scope_path:
        return None
    parent, name = scope_path.rsplit("::", 1)
    return symbol_index.get((parent, name))


def _resolve_callee(
    by_name: dict[str, list[tuple[str, str]]], caller_scope: str, callee: str
) -> str | None:
    """词法可见性：声明作用域链是调用方作用域链前缀 → 可见；同名取最近（链最长）；并列歧义取首。"""
    best_id: str | None = None
    best_len = -1
    for scope, node_id in by_name.get(callee, ()):
        if caller_scope == scope or caller_scope.startswith(scope + "::"):
            if len(scope) > best_len:
                best_id, best_len = node_id, len(scope)
    return best_id


def scan_js_scope_symbols(
    repo: Path,
    project_id: str,
    *,
    parser: LexicalScopeParser | None = None,
    max_symbols: int = _MAX_SYMBOLS_PER_REPO,
) -> tuple[list[GraphNode], list[GraphEdge]]:
    """产出 CODE_FUNCTION 节点 + CALLS 边（同文件内解析）。有界：单仓超限告警截断。"""
    parser = parser or LexicalScopeParser()
    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []
    seen_ids: set[str] = set()
    total = 0
    for f in _iter_files(repo, _SOURCE_SUFFIXES):
        rel = _rel(f, repo)
        if f.name in _SKIP_FILE_NAMES or is_test_source(rel):
            continue
        if _NON_SRC_DIRS.intersection(Path(rel).parts):
            continue
        if total >= max_symbols:
            logger.warning("[js_scope] %s: symbols >= %d, truncated", project_id, max_symbols)
            break
        try:
            text = f.read_text(encoding="utf-8")
        except OSError as exc:
            logger.warning("[js_scope] read fail %s: %s", rel, exc)
            continue
        units = (
            _vue_script_blocks(text) if f.suffix == ".vue" else [("<module>", text, 0)]
        )
        symbol_index: dict[tuple[str, str], str] = {}
        by_name: dict[str, list[tuple[str, str]]] = {}
        calls: list[tuple[CallSite, int, str]] = []  # (调用点, 行偏移, 根作用域)
        for root_scope, body, offset in units:
            symbols, call_sites = parser.parse(body, root_scope)
            for sym in symbols:
                if total >= max_symbols:
                    break
                node = _symbol_node(project_id, rel, sym, offset)
                if node.id in seen_ids:
                    continue
                seen_ids.add(node.id)
                nodes.append(node)
                total += 1
                symbol_index.setdefault((sym.scope_path, sym.name), node.id)
                by_name.setdefault(sym.name, []).append((sym.scope_path, node.id))
            calls.extend((c, offset, root_scope) for c in call_sites)
        for site, offset, root_scope in calls:
            caller_id = _owner_node_id(symbol_index, root_scope, site.scope_path)
            if caller_id is None:
                continue
            target_id = _resolve_callee(by_name, site.scope_path, site.callee)
            if target_id is None or target_id == caller_id:
                continue
            edges.append(GraphEdge(
                source=caller_id,
                target=target_id,
                kind=EdgeKind.CALLS.value,
                meta={"line": site.line + offset, "via": "js_scope"},
            ))
    return nodes, edges


def _symbol_node(project_id: str, rel: str, sym: LocalSymbol, offset: int) -> GraphNode:
    scope_path = sym.scope_path
    return GraphNode(
        id=_symbol_id(project_id, rel, scope_path, sym.name),
        kind=NodeKind.CODE_FUNCTION.value,
        name=sym.name,
        project_id=project_id,
        file=rel,
        language="typescript",
        meta={"scope": scope_path, "symbol_kind": sym.kind, "line": sym.line + offset},
    )


__all__ = ["js_scope_detect", "scan_js_scope_symbols"]
