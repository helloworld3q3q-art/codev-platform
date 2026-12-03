"""前端 API 使用归因解析引擎 —— 页面/组件 --uses_api--> 它实际调用的 frontend_api_call。

 **为什么**: 集中声明 API 的项目(URL.js: `export const PICK_CHECK_TURN = ...`)里, "页面 import
整个注册模块" ≠ "调用其每个接口"。需把端点的调用方精确归因到**真正用了某 api_call 的页面**,
取代"经共享模块 contains 泛连"的过报；无法精确归因时 impact 只把间接路径作为低置信候选。

**设计(策略式, 可扩展 + 低耦合 + 解析高效)**:
- 不同前端有不同"使用模式", 已知两种真实形态:
    ① url_registry 常量按名引用(移动端 / 企业前端): 页面写 `URLRoot.PICK_CHECK_TURN`。
    ② 服务方法封装调用(Vue/React 的 `queryOrders()`): 页面直接调用已建模 API 方法。
  每种是一个 `UsageResolver`; 新增模式 = 加一个 resolver + 注册一行, **不改驱动与既有策略**。
- **每文件源码只读一次**: 驱动统一读 + tokenize, 各策略复用同一 token 集(避免 N 策略 × 全仓 IO)。
- 纯计算, IO 经 `read_source` 注入 → 脱 store / repo 可单测。
"""
from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from codev_platform.core.repos import split_repo_tag
from codev_platform.graph.schema import EdgeKind, GraphEdge, GraphNode, NodeKind

# 源码标识符 token: 一次正则切出全部标识符, 供"引用了哪些已知名字"做集合相交(O(token), 不做 N×M)。
_RE_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_RE_DIRECT_CALL = re.compile(
    r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*(?:<[^;{}()]{0,200}>)?\s*\("
)
_RE_NAMED_IMPORT = re.compile(
    r"\bimport\s+(?:type\s+)?\{(?P<body>[^}]*)\}\s*from\s*"
    r"['\"](?P<module>[^'\"]+)['\"]",
    re.DOTALL,
)
_RE_DEFAULT_IMPORT = re.compile(
    r"\bimport\s+(?:type\s+)?(?P<name>[A-Za-z_$][\w$]*)\s*"
    r"(?:,\s*(?:\{[^}]*\}|\*\s+as\s+[A-Za-z_$][\w$]*)\s*)?from\s*"
    r"['\"](?P<module>[^'\"]+)['\"]",
    re.DOTALL,
)

_SOURCE_NODE_KINDS = (NodeKind.FRONTEND_COMPONENT.value, NodeKind.FRONTEND_MODULE.value)


def _identifier_tokens(text: str) -> set[str]:
    return {m.group(0) for m in _RE_IDENT.finditer(text)}


def _direct_call_names(text: str) -> set[str]:
    """提取直接函数调用名；排除 ``obj.method()``，降低同名成员方法误连。"""
    return {match.group(1) for match in _RE_DIRECT_CALL.finditer(text)}


@dataclass(frozen=True)
class _ImportBinding:
    exported: str
    module: str


def _imported_bindings(text: str) -> dict[str, _ImportBinding]:
    """提取 ES module ``本地名 -> (导出名, 模块源)``；支持 named import alias。"""
    names = {
        match.group("name"): _ImportBinding(
            exported=match.group("name"), module=match.group("module")
        )
        for match in _RE_DEFAULT_IMPORT.finditer(text)
    }
    for match in _RE_NAMED_IMPORT.finditer(text):
        for item in match.group("body").split(","):
            parts = item.strip().removeprefix("type ").split()
            if not parts:
                continue
            exported = parts[0]
            local = parts[-1] if len(parts) >= 3 and parts[-2] == "as" else exported
            names[local] = _ImportBinding(
                exported=exported, module=match.group("module")
            )
    return names


def _index_source_files(nodes: list[GraphNode]) -> dict[str, str]:
    """file -> 源节点 id(页面/组件)。同文件多节点时优先 frontend_component(语义更强)。"""
    out: dict[str, str] = {}
    for n in nodes:
        if n.kind in _SOURCE_NODE_KINDS and n.file:
            cur = out.get(n.file)
            if cur is None or n.kind == NodeKind.FRONTEND_COMPONENT.value:
                out[n.file] = n.id
    return out


_ApiKey = tuple[str, str]
_ApiSourceKey = tuple[str, str, str]
_SOURCE_EXTENSIONS = (".d.ts", ".tsx", ".ts", ".jsx", ".js", ".mjs", ".cjs", ".vue")


def _repo_tag_for_file(file: str | None) -> str:
    tag, _local = split_repo_tag(file or "")
    return tag or ""


def _repo_tag_for_node(node: GraphNode) -> str:
    tag = (node.meta or {}).get("repo_tag")
    return tag if isinstance(tag, str) else _repo_tag_for_file(node.file)


def _module_key(path: str) -> str:
    """把源码文件/模块引用规整为无扩展名的 POSIX 路径，目录入口归一到目录。"""
    normalized = posixpath.normpath(path.replace("\\", "/"))
    for extension in _SOURCE_EXTENSIONS:
        if normalized.endswith(extension):
            normalized = normalized[: -len(extension)]
            break
    if normalized.endswith("/index"):
        normalized = normalized[: -len("/index")]
    return normalized


def _module_key_for_file(file: str | None) -> str:
    _tag, local = split_repo_tag(file or "")
    return _module_key(local)


def _module_key_for_import(importer_file: str, module: str) -> str | None:
    """解析已知项目内 import；裸包名无法安全映射到源码文件时返回 ``None``。"""
    _tag, importer_local = split_repo_tag(importer_file)
    if module.startswith("@/"):
        return _module_key(posixpath.join("src", module[2:]))
    if module.startswith("./") or module.startswith("../"):
        base = posixpath.dirname(importer_local.replace("\\", "/"))
        return _module_key(posixpath.join(base, module))
    return None


def _unique_api_index(
    nodes: list[GraphNode],
    include: Callable[[GraphNode], bool],
) -> dict[_ApiKey, GraphNode]:
    """按仓和名称建立唯一 API 索引；同仓重名失败关闭，跨仓同名互不干扰。"""
    candidates: dict[_ApiKey, dict[str, GraphNode]] = {}
    for node in nodes:
        if (
            node.kind != NodeKind.FRONTEND_API_CALL.value
            or not node.name
            or not include(node)
        ):
            continue
        key = (_repo_tag_for_node(node), node.name)
        candidates.setdefault(key, {}).setdefault(node.id, node)
    return {
        key: next(iter(matches.values()))
        for key, matches in candidates.items()
        if len(matches) == 1
    }


def _unique_api_source_index(
    nodes: list[GraphNode],
    include: Callable[[GraphNode], bool],
) -> dict[_ApiSourceKey, GraphNode]:
    """按仓、声明模块和导出名建唯一索引；只在精确来源仍冲突时失败关闭。"""
    candidates: dict[_ApiSourceKey, dict[str, GraphNode]] = {}
    for node in nodes:
        if (
            node.kind != NodeKind.FRONTEND_API_CALL.value
            or not node.name
            or not node.file
            or not include(node)
        ):
            continue
        key = (_repo_tag_for_node(node), _module_key_for_file(node.file), node.name)
        candidates.setdefault(key, {}).setdefault(node.id, node)
    return {
        key: next(iter(matches.values()))
        for key, matches in candidates.items()
        if len(matches) == 1
    }


def _is_identifier_api(node: GraphNode) -> bool:
    return _RE_IDENT.fullmatch(node.name or "") is not None


class UsageResolver(Protocol):
    """一种前端 API 使用模式的归因策略(两阶段, 为驱动"每文件只读一次"服务)。

    prepare(nodes): 从全量节点建索引; 返回是否有可归因目标(无则驱动跳过该策略)。
    edges_for_file(file, src_id, tokens, direct_calls): 拿标识符/直接调用集合 → 产 uses_api 边。
    """

    name: str

    def prepare(self, nodes: list[GraphNode]) -> bool: ...

    def edges_for_file(
        self,
        file: str,
        src_id: str,
        tokens: set[str],
        direct_calls: set[_ImportBinding],
    ) -> list[GraphEdge]: ...


# url_registry 常量名"像真标识符"的判据: 全大写蛇形 ≥4 字符(GET_NEW_VERSION / PICK_CHECK_TURN)。
# 滤掉 minified bundle 的噪声名(单字母 j/D/N、urls 等)→ 不拿它们去满仓乱匹配制造假 uses 边。
_RE_REAL_CONST = re.compile(r"^[A-Z][A-Z0-9_]{3,}$")


class ConstantReferenceUsageResolver:
    """模式①: url_registry 常量按名引用。页面源码出现常量名(`PICK_CHECK_TURN`)→ 用了该 api_call。

    只认 `url_registry=True` 且名像真标识符的 api_call → 内联 api_call(量化项目)零影响。
    排除常量自身的声明文件(URL.js 里全是声明, 不是"使用方")。
    """

    name = "url_registry_const_ref"

    def __init__(self) -> None:
        self._key_to_api: dict[_ApiKey, str] = {}
        self._decl_file: dict[str, str] = {}
        self._names_by_repo: dict[str, set[str]] = {}

    def prepare(self, nodes: list[GraphNode]) -> bool:
        index = _unique_api_index(
            nodes,
            lambda node: bool((node.meta or {}).get("url_registry"))
            and _RE_REAL_CONST.fullmatch(node.name or "") is not None,
        )
        self._key_to_api = {key: node.id for key, node in index.items()}
        self._decl_file = {node.id: node.file or "" for node in index.values()}
        self._names_by_repo = {}
        for repo_tag, name in index:
            self._names_by_repo.setdefault(repo_tag, set()).add(name)
        return bool(self._key_to_api)

    def edges_for_file(
        self,
        file: str,
        src_id: str,
        tokens: set[str],
        direct_calls: set[_ImportBinding],
    ) -> list[GraphEdge]:
        del direct_calls
        out: list[GraphEdge] = []
        repo_tag = _repo_tag_for_file(file)
        for nm in tokens & self._names_by_repo.get(repo_tag, set()):
            api_id = self._key_to_api[(repo_tag, nm)]
            if file == self._decl_file.get(api_id):   # 声明文件自身不是"使用方"
                continue
            out.append(GraphEdge(source=src_id, target=api_id,
                                 kind=EdgeKind.USES_API.value, confidence=1.0))
        return out


class ServiceMethodCallUsageResolver:
    """模式②: 页面调用已导入的 API 方法，建立精确 ``uses_api`` 边。

    优先用 import 来源模块消歧；来源无法对应且名称也不唯一时 fail-closed。
    对象成员调用不在本策略处理。
    """

    name = "service_method_call"

    def __init__(self) -> None:
        self._key_to_api: dict[_ApiKey, str] = {}
        self._source_key_to_api: dict[_ApiSourceKey, str] = {}
        self._decl_file: dict[str, str] = {}

    def prepare(self, nodes: list[GraphNode]) -> bool:
        fallback_index = _unique_api_index(
            nodes,
            _is_identifier_api,
        )
        source_index = _unique_api_source_index(nodes, _is_identifier_api)
        self._key_to_api = {key: node.id for key, node in fallback_index.items()}
        self._source_key_to_api = {key: node.id for key, node in source_index.items()}
        indexed_nodes = [*fallback_index.values(), *source_index.values()]
        self._decl_file = {node.id: node.file or "" for node in indexed_nodes}
        return bool(self._key_to_api or self._source_key_to_api)

    def edges_for_file(
        self,
        file: str,
        src_id: str,
        tokens: set[str],
        direct_calls: set[_ImportBinding],
    ) -> list[GraphEdge]:
        del tokens
        edges: list[GraphEdge] = []
        repo_tag = _repo_tag_for_file(file)
        for binding in direct_calls:
            source_module = _module_key_for_import(file, binding.module)
            api_id = None
            if source_module is not None:
                api_id = self._source_key_to_api.get(
                    (repo_tag, source_module, binding.exported)
                )
            if api_id is None:
                api_id = self._key_to_api.get((repo_tag, binding.exported))
            if api_id is None:
                continue
            if file == self._decl_file.get(api_id):
                continue
            edges.append(
                GraphEdge(
                    source=src_id,
                    target=api_id,
                    kind=EdgeKind.USES_API.value,
                    confidence=0.9,
                    meta={"resolver": self.name},
                )
            )
        return edges


def _build_resolvers() -> list[UsageResolver]:
    """返回相互独立的 API 使用归因策略。"""
    return [ConstantReferenceUsageResolver(), ServiceMethodCallUsageResolver()]


def resolve_api_usage_edges(
    nodes: list[GraphNode], read_source: Callable[[str], str]
) -> list[GraphEdge]:
    """驱动: 跑全部适用 UsageResolver, 产 page→api_call 精确 uses_api 边。源码每文件只读一次。

    无适用策略(纯内联项目, 无 url_registry 常量)→ 返回 []。(source,target,kind)去重。
    """
    resolvers = [r for r in _build_resolvers() if r.prepare(nodes)]
    if not resolvers:
        return []
    file_node = _index_source_files(nodes)
    edges: list[GraphEdge] = []
    seen: set[tuple[str, str, str]] = set()
    for file, src_id in file_node.items():
        text = read_source(file)
        if not text:
            continue
        tokens = _identifier_tokens(text)
        bindings = _imported_bindings(text)
        direct_calls = {
            bindings[local] for local in _direct_call_names(text) if local in bindings
        }
        for r in resolvers:
            for e in r.edges_for_file(file, src_id, tokens, direct_calls):
                key = (e.source, e.target, e.kind)
                if key in seen:
                    continue
                seen.add(key)
                edges.append(e)
    return edges
