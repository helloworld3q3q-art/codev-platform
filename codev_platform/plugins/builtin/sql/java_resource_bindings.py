"""Java ``DSContext.customization`` 到 SQL 资源 Key 的确定性绑定提取。

支持直接字面量/静态 String 常量，以及一跳包装方法中“参数原样传给 customization”的场景。
包装识别基于方法签名和参数位置，不包含项目名、目录或业务 Key 特判。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from codev_platform.graph.schema import EdgeKind, GraphEdge, GraphNode, NodeKind
from codev_platform.plugins.builtin.sql.java_source import (
    JavaCall,
    JavaMethod,
    iter_java_calls,
    iter_java_methods,
    mask_java_non_code,
    matching_pair,
)


_KEY_PATTERN = r"[A-Za-z0-9_.:/@-]+"
_RE_CLASS = re.compile(r"\bclass\s+(?P<name>[A-Za-z_$][\w$]*)", re.ASCII)
_RE_STRING_CONSTANT = re.compile(
    rf"(?m)\b(?:(?:public|protected|private)\s+)?"
    rf"(?:(?:static\s+final)|(?:final\s+static))\s+String\s+"
    rf"(?P<name>[A-Za-z_$][\w$]*)\s*=\s*\"(?P<value>{_KEY_PATTERN})\"\s*;",
    re.ASCII,
)
_RE_STRING_LITERAL = re.compile(rf'^\s*"(?P<value>{_KEY_PATTERN})"\s*$', re.ASCII)
_RE_REFERENCE = re.compile(
    r"^[A-Za-z_$][\w$]*(?:\s*\.\s*[A-Za-z_$][\w$]*)*$", re.ASCII
)


def has_java_resource_binding_signal(text: str) -> bool:
    return "DSContext" in text and "customization" in text


@dataclass(slots=True)
class _StringConstants:
    qualified: dict[str, set[str]] = field(default_factory=dict)
    simple: dict[str, set[str]] = field(default_factory=dict)

    def add(self, class_name: str | None, name: str, value: str) -> None:
        self.simple.setdefault(name, set()).add(value)
        if class_name:
            self.qualified.setdefault(f"{class_name}.{name}", set()).add(value)

    def resolve(self, expression: str) -> tuple[str, str] | None:
        expr = _strip_outer_parentheses(expression.strip())
        literal = _RE_STRING_LITERAL.fullmatch(expr)
        if literal:
            return literal.group("value"), "literal"
        if not _RE_REFERENCE.fullmatch(expr):
            return None
        ref = re.sub(r"\s+", "", expr)
        direct = self.qualified.get(ref, set())
        if len(direct) == 1:
            return next(iter(direct)), "constant"
        parts = ref.split(".")
        if len(parts) >= 2:
            direct = self.qualified.get(".".join(parts[-2:]), set())
            if len(direct) == 1:
                return next(iter(direct)), "constant"
        values = self.simple.get(parts[-1], set())
        if len(values) == 1:
            return next(iter(values)), "constant"
        return None


@dataclass(frozen=True, slots=True)
class _ParsedMethod:
    rel: str
    src: str
    method: JavaMethod


def _strip_outer_parentheses(expression: str) -> str:
    value = expression
    while value.startswith("("):
        close_idx = matching_pair(value, 0, "(", ")")
        if close_idx != len(value) - 1:
            break
        value = value[1:-1].strip()
    return value


def _constant_index(java_srcs: list[tuple[str, str]]) -> _StringConstants:
    constants = _StringConstants()
    for _rel, src in java_srcs:
        masked = mask_java_non_code(src)
        class_match = _RE_CLASS.search(masked)
        class_name = class_match.group("name") if class_match else None
        for match in _RE_STRING_CONSTANT.finditer(src):
            if masked[match.start()].isspace():
                continue
            constants.add(class_name, match.group("name"), match.group("value"))
    return constants


def _is_customization(call: JavaCall) -> bool:
    parts = call.callee.split(".")
    return (
        len(parts) >= 2
        and parts[-1] == "customization"
        and parts[-2].lower() == "dscontext"
    )


def _wrapper_contracts(methods: list[_ParsedMethod]) -> dict[tuple[str, int], set[int]]:
    """返回 ``(包装方法名, 参数个数) -> 传入 DSContext Key 的参数位置``。"""
    wrappers: dict[tuple[str, int], set[int]] = {}
    for parsed in methods:
        method = parsed.method
        for call in iter_java_calls(method.body):
            if not _is_customization(call) or not call.args:
                continue
            argument = _strip_outer_parentheses(call.args[0].strip())
            for index, param in enumerate(method.params):
                if argument == param:
                    wrappers.setdefault((method.name, len(method.params)), set()).add(index)
    return wrappers


def _binding_position(parsed: _ParsedMethod, call: JavaCall) -> tuple[int, int]:
    absolute = parsed.method.body_offset + call.offset
    line = parsed.src.count("\n", 0, absolute) + 1
    previous_newline = parsed.src.rfind("\n", 0, absolute)
    return line, absolute - previous_newline


def _emit_binding(
    parsed: _ParsedMethod,
    call: JavaCall,
    project_id: str,
    key: str,
    key_source: str,
    binding_kind: str,
    confidence: float,
    *,
    via_method: str | None = None,
) -> tuple[GraphNode, GraphNode, GraphEdge]:
    method = parsed.method
    line, column = _binding_position(parsed, call)
    function_id = f"{project_id}:backend_function:{parsed.rel}:{method.name}"
    binding_id = f"{project_id}:resource_binding:sql:{parsed.rel}:{line}:{column}:{key}"
    binding_meta = {
        "resource_type": "sql",
        "resource_key": key,
        "namespace": "",
        "binding_kind": binding_kind,
        "key_source": key_source,
        "sink": "DSContext.customization",
        "column": column,
    }
    if via_method:
        binding_meta["via_method"] = via_method
    function = GraphNode(
        id=function_id,
        kind=NodeKind.BACKEND_FUNCTION.value,
        name=method.name,
        project_id=project_id,
        file=parsed.rel,
        line=method.line,
        language="java",
        meta={"resource_access": True},
    )
    binding = GraphNode(
        id=binding_id,
        kind=NodeKind.RESOURCE_BINDING.value,
        name=key,
        project_id=project_id,
        file=parsed.rel,
        line=line,
        language="java",
        meta=binding_meta,
    )
    edge = GraphEdge(
        source=function_id,
        target=binding_id,
        kind=EdgeKind.USES_RESOURCE.value,
        confidence=confidence,
        meta={"binding_kind": binding_kind},
    )
    return function, binding, edge


def scan_java_sql_resource_bindings(
    java_srcs: list[tuple[str, str]], project_id: str
) -> tuple[list[GraphNode], list[GraphEdge]]:
    """提取 Java 方法中的 SQL Key 使用点，不负责把 Key 链接到具体资源文件。"""
    constants = _constant_index(java_srcs)
    methods = [
        _ParsedMethod(rel=rel, src=src, method=method)
        for rel, src in java_srcs
        for method in iter_java_methods(src)
    ]
    wrappers = _wrapper_contracts(methods)
    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []
    seen_nodes: set[str] = set()
    seen_edges: set[tuple[str, str, str]] = set()

    def add(binding: tuple[GraphNode, GraphNode, GraphEdge]) -> None:
        function, binding_node, edge = binding
        for node in (function, binding_node):
            if node.id not in seen_nodes:
                seen_nodes.add(node.id)
                nodes.append(node)
        edge_key = (edge.source, edge.target, edge.kind)
        if edge_key not in seen_edges:
            seen_edges.add(edge_key)
            edges.append(edge)

    for parsed in methods:
        for call in iter_java_calls(parsed.method.body):
            if _is_customization(call) and call.args:
                resolved = constants.resolve(call.args[0])
                if resolved:
                    key, key_source = resolved
                    add(_emit_binding(
                        parsed,
                        call,
                        project_id,
                        key,
                        key_source,
                        "direct",
                        1.0,
                    ))

            wrapper_name = call.callee.rsplit(".", 1)[-1]
            for argument_index in wrappers.get((wrapper_name, len(call.args)), ()):
                resolved = constants.resolve(call.args[argument_index])
                if not resolved:
                    continue
                key, key_source = resolved
                add(_emit_binding(
                    parsed,
                    call,
                    project_id,
                    key,
                    key_source,
                    "wrapper",
                    0.9,
                    via_method=wrapper_name,
                ))
    return nodes, edges
