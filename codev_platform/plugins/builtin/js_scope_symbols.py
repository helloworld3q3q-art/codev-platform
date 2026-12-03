"""builtin.js_scope_symbols - JS/TS 函数作用域符号（通用，跨框架）插件。

薄适配（框架插拔约定）：解析与映射在 `_stack_scan.js_scope*`；本插件只做 detect/analyze
编排与能力声明。detect **不绑框架**（任意 js/ts/vue 即适用，React/Vue/纯工具库通吃），
产出 `code_function` 节点 + 同文件 `calls` 边（详见 _stack_scan/js_scope.py 模块 docstring）。
"""
from __future__ import annotations

from pathlib import Path

from codev_platform.graph.schema import AnalyzerResult, NodeKind, ProvSource
from codev_platform.plugins.base import AnalyzerPlugin
from codev_platform.plugins.builtin import _stack_scan

PLUGIN_NAME = "builtin.js_scope_symbols"


class JsScopeSymbolsPlugin(AnalyzerPlugin):
    name = PLUGIN_NAME
    version = "0.1.0"
    prov_source = ProvSource.REGEX.value
    produces = (NodeKind.CODE_FUNCTION.value,)

    def detect(self, repo_path: Path) -> bool:
        return _stack_scan.js_scope_detect(Path(repo_path))

    def analyze(self, repo_path: Path, project_id: str) -> AnalyzerResult:
        result = AnalyzerResult(plugin=PLUGIN_NAME)
        nodes, edges = _stack_scan.scan_js_scope_symbols(Path(repo_path), project_id)
        result.nodes.extend(nodes)
        result.edges.extend(edges)
        return result
