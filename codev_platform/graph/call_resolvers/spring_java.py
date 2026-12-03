"""Spring/Java 调用解析器：补字段注入调用在 CodeGraph 中断开的确定性边。

只解析 endpoint 对应 Controller 的 handler，并按
``字段接收者 -> 声明类型 -> 同类同名 backend_function`` 匹配。任一步不唯一即跳过，
不使用全仓方法名 BFS，避免不同 Service 的同名方法串台。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from codev_platform.graph.schema import (
    EdgeKind,
    GraphEdge,
    GraphNode,
    NodeKind,
    ProvSource,
)

_NAME = "spring_java"
_CONFIDENCE = 0.95
_JAVA_LANGUAGES = frozenset({"java"})

_RE_NON_CODE = re.compile(
    r'""".*?"""|//[^\r\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
    re.DOTALL,
)
_RE_FIELD = re.compile(
    r"(?m)^[ \t]*(?:@[\w$.]+(?:\s*\([^;]*?\))?\s*)*"
    r"(?:private|protected|public)\s+"
    r"(?:(?:static|final|transient|volatile)\s+)*"
    r"(?P<type>[A-Za-z_$][\w$.]*)(?:\s*<[^;=]+>)?(?:\s*\[\s*\])?\s+"
    r"(?P<name>[A-Za-z_$][\w$]*)\s*(?:=[^;]*)?;",
    re.DOTALL,
)
_RE_METHOD = re.compile(
    r"(?m)^[ \t]*(?:public|private|protected)\s+"
    r"(?:(?:abstract|default|final|native|static|strictfp|synchronized)\s+)*"
    r"(?:<[^>{};]+>\s+)?[\w$<>\[\],.?]+\s+"
    r"(?P<name>[A-Za-z_$][\w$]*)\s*\([^;{}]*\)\s*"
    r"(?:throws\s+[^{]+)?\{",
)
_RE_RECEIVER_CALL = re.compile(
    r"(?<![\w$.])(?:this\s*\.\s*)?(?P<receiver>[A-Za-z_$][\w$]*)\s*\.\s*"
    r"(?P<method>[A-Za-z_$][\w$]*)\s*\("
)

_FunctionKey = tuple[str, str]


@dataclass(frozen=True)
class _ControllerModel:
    field_types: dict[str, str]
    method_bodies: dict[str, str]


def _mask_non_code(text: str) -> str:
    """等长屏蔽注释和字面量，保留换行与花括号位置。"""
    return _RE_NON_CODE.sub(
        lambda match: re.sub(r"[^\r\n]", " ", match.group(0)), text
    )


def _matching_brace(text: str, opening: int) -> int | None:
    depth = 0
    for index in range(opening, len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                return index
    return None


def _unique_values(candidates: dict[str, list[str]]) -> dict[str, str]:
    return {
        key: values[0]
        for key, values in candidates.items()
        if len(set(values)) == 1
    }


def _single_definitions(candidates: dict[str, list[str]]) -> dict[str, str]:
    return {key: values[0] for key, values in candidates.items() if len(values) == 1}


def _parse_controller(text: str) -> _ControllerModel:
    masked = _mask_non_code(text)
    fields: dict[str, list[str]] = {}
    for match in _RE_FIELD.finditer(masked):
        declared_type = match.group("type").rsplit(".", 1)[-1]
        fields.setdefault(match.group("name"), []).append(declared_type)

    bodies: dict[str, list[str]] = {}
    for match in _RE_METHOD.finditer(masked):
        opening = match.end() - 1
        closing = _matching_brace(masked, opening)
        if closing is not None:
            bodies.setdefault(match.group("name"), []).append(
                masked[opening + 1:closing]
            )
    return _ControllerModel(
        field_types=_unique_values(fields),
        method_bodies=_single_definitions(bodies),
    )


def _is_java_endpoint(node: GraphNode) -> bool:
    return (
        node.kind == NodeKind.BACKEND_ENDPOINT.value
        and (node.language or "").lower() in _JAVA_LANGUAGES
    )


def _is_java_function(node: GraphNode) -> bool:
    return (
        node.kind == NodeKind.BACKEND_FUNCTION.value
        and (node.language or "").lower() in _JAVA_LANGUAGES
        and bool(node.file)
        and str(node.file).lower().endswith(".java")
    )


def _function_key(node: GraphNode) -> _FunctionKey:
    file = str(node.file or "").replace("\\", "/")
    return PurePosixPath(file).stem, node.name


def _unique_function_index(nodes: list[GraphNode]) -> dict[_FunctionKey, GraphNode]:
    candidates: dict[_FunctionKey, dict[str, GraphNode]] = {}
    for node in nodes:
        if _is_java_function(node):
            candidates.setdefault(_function_key(node), {}).setdefault(node.id, node)
    return {
        key: next(iter(matches.values()))
        for key, matches in candidates.items()
        if len(matches) == 1
    }


def _controller_file(endpoint: GraphNode) -> str | None:
    explicit = (endpoint.meta or {}).get("controller_file")
    candidate = explicit if isinstance(explicit, str) else endpoint.file
    return candidate if isinstance(candidate, str) and candidate else None


def _read_controller(repo: Path, relative_file: str) -> str | None:
    relative = PurePosixPath(relative_file.replace("\\", "/"))
    if relative.is_absolute() or ".." in relative.parts:
        return None
    path = repo.joinpath(*relative.parts)
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def _handler(endpoint: GraphNode) -> str | None:
    value = (endpoint.meta or {}).get("handler")
    return value if isinstance(value, str) and value else None


def _direct_calls(body: str) -> list[tuple[str, str]]:
    return sorted(
        {(match.group("receiver"), match.group("method"))
         for match in _RE_RECEIVER_CALL.finditer(body)}
    )


class SpringJavaCallResolver:
    """解析 Spring handler 对注入 Service 字段的直接调用。"""

    name = _NAME
    prov_source = ProvSource.REGEX.value

    def applies(self, repo: Path, nodes: list[GraphNode]) -> bool:
        del repo
        return (
            any(_is_java_endpoint(node) for node in nodes)
            and any(_is_java_function(node) for node in nodes)
        )

    def resolve(
        self, repo: Path, project_id: str, nodes: list[GraphNode]
    ) -> list[GraphEdge]:
        del project_id
        functions = _unique_function_index(nodes)
        models: dict[str, _ControllerModel | None] = {}
        edges: list[GraphEdge] = []
        seen: set[tuple[str, str]] = set()
        for endpoint in (node for node in nodes if _is_java_endpoint(node)):
            handler = _handler(endpoint)
            controller_file = _controller_file(endpoint)
            if handler is None or controller_file is None:
                continue
            if controller_file not in models:
                source = _read_controller(repo, controller_file)
                models[controller_file] = (
                    _parse_controller(source) if source is not None else None
                )
            model = models[controller_file]
            if model is None or handler not in model.method_bodies:
                continue
            for receiver, method in _direct_calls(model.method_bodies[handler]):
                receiver_type = model.field_types.get(receiver)
                target = functions.get((receiver_type or "", method))
                if target is None or (endpoint.id, target.id) in seen:
                    continue
                seen.add((endpoint.id, target.id))
                edges.append(
                    GraphEdge(
                        source=endpoint.id,
                        target=target.id,
                        kind=EdgeKind.CALLS.value,
                        confidence=_CONFIDENCE,
                        meta={
                            "resolver": _NAME,
                            "receiver_type": receiver_type,
                            "via_handler": handler,
                        },
                    )
                )
        return edges


def register_into() -> None:
    from codev_platform.graph.call_resolvers.base import register_resolver

    register_resolver(SpringJavaCallResolver())
