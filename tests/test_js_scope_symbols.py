"""js_scope 通用符号引擎 + 仓扫描 + 插件契约测试（2026-12-03 验证矩阵的单测化）。

矩阵（"不能只针对一个项目"）：Vue setup 局部函数 / 纯 .ts composable return{} /
通用箭头与函数声明 / 纯 Java 仓零产出 / 同名跨文件与跨作用域隔离 / fail-open。
"""
from __future__ import annotations

from codev_platform.plugins.builtin import _stack_scan
from codev_platform.plugins.builtin._stack_scan.js_scope import LexicalScopeParser
from codev_platform.plugins.builtin.js_scope_symbols import (
    PLUGIN_NAME,
    JsScopeSymbolsPlugin,
)
from codev_platform.graph.schema import EdgeKind, NodeKind

_PARSER = LexicalScopeParser()


# ---------------- 引擎层（纯文本，零 schema 依赖） ----------------

def test_engine_extracts_setup_local_functions():
    """Vue setup 局部函数型（handleSave 案例）。"""
    text = "const handleSave = async () => {\n  await submitRow()\n}\nfunction submitRow() {}\n"
    symbols, calls = _PARSER.parse(text, "setup")
    names = {(s.name, s.scope_path, s.kind) for s in symbols}
    assert ("handleSave", "setup", "function") in names
    assert ("submitRow", "setup", "function") in names
    assert ("handleSave", "setup::handleSave", "function") not in names  # 归属最深=setup 本层
    assert any(c.callee == "submitRow" and c.scope_path == "setup::handleSave" for c in calls)


def test_engine_composable_return_members():
    """纯 .ts composable return{} 暴露型（saveDialogRow/deleteRow 案例）。"""
    text = (
        "export function useOrderDetailEditor() {\n"
        "  const deleteRow = (id) => {\n    removeAt(id)\n  }\n"
        "  const saveDialogRow = () => {}\n"
        "  function removeAt(i) {}\n"
        "  return { deleteRow, saveDialogRow }\n"
        "}\n"
    )
    symbols, calls = _PARSER.parse(text, "<module>")
    scoped = {(s.name, s.scope_path) for s in symbols}
    assert ("useOrderDetailEditor", "<module>") in scoped
    assert ("deleteRow", "<module>::useOrderDetailEditor") in scoped
    assert ("saveDialogRow", "<module>::useOrderDetailEditor") in scoped
    assert any(
        c.callee == "removeAt" and c.scope_path == "<module>::useOrderDetailEditor::deleteRow"
        for c in calls
    )


def test_engine_same_name_nested_scopes_stay_isolated():
    text = (
        "function a() {\n  const dup = () => {}\n}\n"
        "function b() {\n  const dup = () => {}\n}\n"
    )
    symbols, _ = _PARSER.parse(text, "<module>")
    dups = [(s.name, s.scope_path) for s in symbols if s.name == "dup"]
    assert {p for _, p in dups} == {"<module>::a", "<module>::b"}


def test_engine_masking_ignores_braces_in_strings_and_comments():
    text = "const s = \"{ not a scope: () => }\";\n// const fake = () => {\nconst real = () => {}\n"
    symbols, _ = _PARSER.parse(text, "<module>")
    names = {s.name for s in symbols}
    assert "real" in names
    assert "fake" not in names
    assert "s" not in names  # 字符串值声明不是函数


def test_engine_ts_type_annotated_arrow():
    """saveDialogRow 真身形态：async 箭头 + TS 返回类型标注（2026-12-03 翻案实证缺口）。"""
    text = (
        "function useEditor() {\n"
        "  const saveDialogRow = async (row: TR): Promise<boolean> => {\n"
        "    return true\n"
        "  }\n"
        "  const pick = async <T>(x: T): Promise<T> => x\n"
        "  return { saveDialogRow }\n"
        "}\n"
    )
    symbols, _ = _PARSER.parse(text, "<module>")
    scoped = {(s.name, s.scope_path) for s in symbols}
    assert ("saveDialogRow", "<module>::useEditor") in scoped
    assert ("pick", "<module>::useEditor") in scoped


def test_engine_semicolonless_previous_line():
    """无分号风格：前一行以 ) 结尾时声明仍须命中（saveDialogRow 真实根因二号）。"""
    text = (
        "function useEditor() {\n"
        "  const rows = computed(buildRows)\n"
        "  const saveDialogRow = async (row) => true\n"
        "  return { saveDialogRow }\n"
        "}\n"
    )
    symbols, _ = _PARSER.parse(text, "<module>")
    names = {(s.name, s.scope_path) for s in symbols}
    assert ("saveDialogRow", "<module>::useEditor") in names


def test_engine_fail_open_on_garbage():
    symbols, calls = _PARSER.parse("\x00\x01{{{{}}}} \"''`", "<module>")
    assert isinstance(symbols, list) and isinstance(calls, list)


# ---------------- 扫描层（框架适配 + 映射） ----------------

def _write_repo(tmp_path, files: dict[str, str]):
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return tmp_path


_VUE_FIXTURE = """<template><div/></template>
<script setup lang="ts">
const handleSave = async () => {
  await submitRow()
}
function submitRow() {}
</script>
"""

_COMPOSABLE_FIXTURE = (
    "export function useOrderDetailEditor() {\n"
    "  const deleteRow = (id) => {\n    removeAt(id)\n  }\n"
    "  const saveDialogRow = () => {}\n"
    "  function removeAt(i) {}\n"
    "  return { deleteRow, saveDialogRow }\n"
    "}\n"
)


def test_scan_vue_setup_nodes_use_file_lines(tmp_path):
    _write_repo(tmp_path, {"src/Editor.vue": _VUE_FIXTURE})
    nodes, edges = _stack_scan.scan_js_scope_symbols(tmp_path, "demo-workspace")
    save = [n for n in nodes if n.name == "handleSave"]
    assert len(save) == 1
    assert save[0].kind == NodeKind.CODE_FUNCTION.value
    assert save[0].meta["line"] == 3  # .vue 文件真实行号（块偏移已映射）
    calls = [e for e in edges if e.kind == EdgeKind.CALLS.value]
    assert any(e.meta["line"] == 4 for e in calls)  # await submitRow() 在 .vue 第 4 行


def test_scan_composable_call_edge_resolved(tmp_path):
    _write_repo(tmp_path, {"src/useOrderDetailEditor.ts": _COMPOSABLE_FIXTURE})
    nodes, edges = _stack_scan.scan_js_scope_symbols(tmp_path, "demo-workspace")
    assert {n.name for n in nodes} >= {"useOrderDetailEditor", "deleteRow", "saveDialogRow", "removeAt"}
    delete = next(n for n in nodes if n.name == "deleteRow")
    remove = next(n for n in nodes if n.name == "removeAt")
    assert any(e.source == delete.id and e.target == remove.id for e in edges)


def test_scan_same_name_files_isolated(tmp_path):
    _write_repo(tmp_path, {
        "src/a.ts": "export function wrapA() {\n  const deleteRow = () => {}\n  return { deleteRow }\n}\n",
        "src/b.ts": "export function wrapB() {\n  const deleteRow = () => {}\n  return { deleteRow }\n}\n",
    })
    nodes, _ = _stack_scan.scan_js_scope_symbols(tmp_path, "demo-workspace")
    dups = [n for n in nodes if n.name == "deleteRow"]
    assert len(dups) == 2
    assert len({n.id for n in dups}) == 2  # id 三段去歧义，互不污染


def test_java_only_repo_zero_output(tmp_path):
    _write_repo(tmp_path, {"src/Main.java": "class Main { void run() {} }"})
    assert _stack_scan.js_scope_detect(tmp_path) is False
    nodes, edges = _stack_scan.scan_js_scope_symbols(tmp_path, "demo-workspace")
    assert nodes == [] and edges == []


def test_detect_is_framework_generic(tmp_path):
    _write_repo(tmp_path, {"lib/util.ts": "export const clamp = (x) => x\n"})
    assert _stack_scan.js_scope_detect(tmp_path) is True


def test_scan_respects_symbol_bound(tmp_path):
    _write_repo(tmp_path, {
        "src/many.ts": "function a() { const f1 = () => {}\n const f2 = () => {}\n }\n",
    })
    nodes, _ = _stack_scan.scan_js_scope_symbols(tmp_path, "demo-workspace", max_symbols=1)
    assert len(nodes) == 1  # 有界截断


def test_tests_and_typings_are_skipped(tmp_path):
    _write_repo(tmp_path, {
        "src/ok.ts": "export const real = () => {}\n",
        "src/__tests__/ok.spec.ts": "const tested = () => {}\n",
        "src/typings.d.ts": "declare const x: any\n",
    })
    nodes, _ = _stack_scan.scan_js_scope_symbols(tmp_path, "demo-workspace")
    assert {n.name for n in nodes} == {"real"}


def test_build_assets_dirs_are_skipped(tmp_path):
    """编译产物不入图（smart56-vue/assets 实测混入教训）。"""
    _write_repo(tmp_path, {
        "src/real.ts": "export const live = () => {}\n",
        "assets/js/hot-WKudj42U.js": "var k=function(){const old=function(){}}\n",
        "dist/bundle.js": "const packed = () => {}\n",
    })
    nodes, _ = _stack_scan.scan_js_scope_symbols(tmp_path, "demo-workspace")
    assert {n.name for n in nodes} == {"live"}


# ---------------- 插件契约 ----------------

def test_plugin_declares_capability_and_analyzes(tmp_path):
    plugin = JsScopeSymbolsPlugin()
    assert plugin.name == PLUGIN_NAME
    assert plugin.produces == (NodeKind.CODE_FUNCTION.value,)
    assert plugin.prov_source is not None
    _write_repo(tmp_path, {"src/x.ts": _COMPOSABLE_FIXTURE})
    assert plugin.detect(tmp_path) is True
    result = plugin.analyze(tmp_path, "demo-workspace")
    assert result.plugin == PLUGIN_NAME
    assert any(n.name == "deleteRow" for n in result.nodes)
