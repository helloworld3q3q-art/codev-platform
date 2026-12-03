"""动态资源绑定链接器。

语言/框架插件负责产出 ``resource`` 与 ``resource_binding`` 节点；本模块只按中性元数据
做确定性链接，不读取源码，也不依赖任何具体项目或框架。这样新增模板、消息主题等资源类型时，
只需增加对应扫描器，不需要修改链接算法。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from codev_platform.graph.schema import EdgeKind, GraphEdge, GraphNode, NodeKind


@dataclass(frozen=True, slots=True)
class ResourceIdentity:
    """资源匹配键；repo_tag 防止同一逻辑项目的多个仓因同名 Key 串线。"""

    project_id: str
    repo_tag: str
    resource_type: str
    namespace: str
    key: str


@dataclass(slots=True)
class ResourceLinkResult:
    edges: list[GraphEdge] = field(default_factory=list)
    unresolved_binding_ids: list[str] = field(default_factory=list)
    ambiguous_binding_ids: list[str] = field(default_factory=list)


def _identity(node: GraphNode) -> ResourceIdentity | None:
    meta = node.meta or {}
    resource_type = str(meta.get("resource_type") or "").strip().lower()
    key = str(meta.get("resource_key") or "").strip()
    if not resource_type or not key:
        return None
    return ResourceIdentity(
        project_id=node.project_id,
        repo_tag=str(meta.get("repo_tag") or ""),
        resource_type=resource_type,
        namespace=str(meta.get("namespace") or "").strip(),
        key=key,
    )


def link_resource_bindings(nodes: list[GraphNode]) -> ResourceLinkResult:
    """把绑定点链接到同项目、同仓、同类型/命名空间/Key 的资源。

    唯一匹配是确定边；同一个 Key 对应多个资源时保留全部候选并降置信度，供查询展示但不进入
    ``certain_only`` 结论；没有候选时保留绑定节点本身，由摘要暴露未解析数量。
    """
    resources: dict[ResourceIdentity, list[GraphNode]] = {}
    bindings: list[tuple[GraphNode, ResourceIdentity]] = []
    for node in nodes:
        identity = _identity(node)
        if identity is None:
            continue
        if node.kind == NodeKind.RESOURCE.value:
            resources.setdefault(identity, []).append(node)
        elif node.kind == NodeKind.RESOURCE_BINDING.value:
            bindings.append((node, identity))

    result = ResourceLinkResult()
    for binding, identity in sorted(bindings, key=lambda item: item[0].id):
        candidates = sorted(resources.get(identity, ()), key=lambda node: node.id)
        if not candidates:
            result.unresolved_binding_ids.append(binding.id)
            continue
        ambiguous = len(candidates) > 1
        if ambiguous:
            result.ambiguous_binding_ids.append(binding.id)
        for resource in candidates:
            result.edges.append(
                GraphEdge(
                    source=binding.id,
                    target=resource.id,
                    kind=EdgeKind.RESOLVES_TO.value,
                    confidence=0.5 if ambiguous else 1.0,
                    meta={
                        "match": "ambiguous" if ambiguous else "exact",
                        "candidate_count": len(candidates),
                        "resource_type": identity.resource_type,
                        "resource_key": identity.key,
                    },
                )
            )
    return result
