"""多根 ingest 的仓命名空间 —— 给源码实体打仓维度，并在读侧还原前端文件路径。

**问题**: 前端节点 id/file 以"仓相对路径"为锚, 无仓维度。两个 extra_repos 有同相对路径文件
(各自 `src/pages/index.vue`)→ 同 id → merge first-wins 静默丢后仓节点 + 边重锚到幸存节点
(幻影扇出), 污染 find_impacted_pages / page_dependencies。

**做法**: 把"属于哪个仓 / 怎么编码 tag / 怎么还原"这个横切概念收在一处。前端与资源节点的
id/file 一起命名空间；后端 endpoint/function 只命名空间 id，file 保持仓内相对路径供 CodeGraph join。
跨层 linker 按 URL 元数据匹配，不依赖 endpoint id，因此不会被仓前缀切断。主仓 tag=''，既有
单仓 id/file 一字不变。

桥(frontend_bridge)按 `node.file` 匹配；api_usage 从 file/meta 取 repo tag 后按 `tag + name`
建立唯一索引。按 file 读盘时统一经 `resolve` 还原来源仓和真实相对路径。
"""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from codev_platform.core.repos import RepoSpec, repo_specs_from_roots, resolve_tagged_value
from codev_platform.graph.schema import AnalyzerResult, GraphNode, NodeKind

# 同一逻辑项目内必须按仓区分的源码实体。表/列是资源身份，需由 datasource 维度区分，不能
# 在这里机械按仓拆开。
_REPO_SCOPED_KINDS = frozenset({
    NodeKind.FRONTEND_COMPONENT.value,
    NodeKind.FRONTEND_MODULE.value,
    NodeKind.FRONTEND_ROUTE.value,
    NodeKind.FRONTEND_API_CALL.value,
    NodeKind.BACKEND_ENDPOINT.value,
    NodeKind.BACKEND_FUNCTION.value,
    NodeKind.RESOURCE.value,
    NodeKind.RESOURCE_BINDING.value,
})
_FILE_NAMESPACED_KINDS = frozenset({
    NodeKind.FRONTEND_COMPONENT.value,
    NodeKind.FRONTEND_MODULE.value,
    NodeKind.FRONTEND_ROUTE.value,
    NodeKind.FRONTEND_API_CALL.value,
    NodeKind.RESOURCE.value,
    NodeKind.RESOURCE_BINDING.value,
})
class RepoScope:
    """多根仓命名空间编码器。构造期为每仓定一个稳定且仓间唯一的 tag(主仓=''):
      - `localize(result, repo)`  写侧: 原地给该仓源码节点打 tag, 边端点同步改写。
      - `nodes_for_repo(nodes, repo)` 调用解析侧: 返回该仓源码节点 + 全局资源节点。
      - `resolve(file)`           读侧: tagged file → (来源仓根, 真实相对路径), 供按 file 读盘还原。
    单仓(无 extra)→ 全程 no-op / 透传。纯逻辑(localize/resolve 不做 IO)→ 可脱离 store 单测。"""

    def __init__(self, repos: Sequence[Path | RepoSpec]) -> None:
        entries = list(repos)
        if all(isinstance(entry, RepoSpec) for entry in entries):
            specs = [entry for entry in entries if isinstance(entry, RepoSpec)]
        elif all(isinstance(entry, Path) for entry in entries):
            specs = repo_specs_from_roots([
                entry for entry in entries if isinstance(entry, Path)
            ])
        else:
            raise TypeError("repos must contain only Path or only RepoSpec values")

        tags = [spec.tag for spec in specs]
        if len(tags) != len(set(tags)):
            raise ValueError("repo tags must be unique")
        self._specs = specs
        self._spec_by_repo = {str(spec.root): spec for spec in specs}

    def tag_for(self, repo: Path) -> str:
        spec = self._spec_by_repo.get(str(repo))
        return spec.tag if spec is not None else ""

    def localize(self, result: AnalyzerResult, repo: Path) -> None:
        """给仓级源码节点记录 repo_tag；extra 仓再改写节点 id 和需定位的 file。"""
        spec = self._spec_by_repo.get(str(repo))
        tag = spec.tag if spec is not None else ""
        idmap: dict[str, str] = {}
        for n in result.nodes:
            if n.kind not in _REPO_SCOPED_KINDS:
                continue
            n.meta = dict(n.meta or {})
            n.meta["repo_tag"] = tag
            if spec is not None and tag:
                old_id = n.id
                idmap[old_id] = spec.local_ref(old_id)
                n.id = idmap[old_id]
                if n.file and n.kind in _FILE_NAMESPACED_KINDS:
                    n.file = spec.local_file(n.file)
            if tag and n.kind in _FILE_NAMESPACED_KINDS:
                n.meta["repo_root"] = str(repo)
        for e in result.edges:
            e.source = idmap.get(e.source, e.source)
            e.target = idmap.get(e.target, e.target)

    def nodes_for_repo(self, nodes: list[GraphNode], repo: Path) -> list[GraphNode]:
        """返回该仓源码节点及项目级资源节点；旧的无标签源码节点只归主仓。"""
        expected = self.tag_for(repo)
        selected: list[GraphNode] = []
        for node in nodes:
            if node.kind not in _REPO_SCOPED_KINDS:
                selected.append(node)
                continue
            actual = (node.meta or {}).get("repo_tag")
            if actual == expected or (actual is None and not expected):
                selected.append(node)
        return selected

    def resolve(self, file: str) -> tuple[Path | None, str]:
        """tagged file → (来源仓根, 真实相对路径)。无 tag / 未知 tag → (None, 原样): 调用方回退遍历全仓。"""
        spec, local = resolve_tagged_value(self._specs, file)
        return (spec.root, local) if spec is not None else (None, file)
