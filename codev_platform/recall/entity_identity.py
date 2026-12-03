"""跨召回 lane 的源码实体身份解析与安全归并。"""
from __future__ import annotations

import logging

from codev_platform.core.repos import project_codegraph_dbs, split_repo_tag
from codev_platform.recall.fusion import LaneResult
from codev_platform.recall.repo_scope import RecallRepoScope


logger = logging.getLogger(__name__)

_CALLABLE_KINDS = frozenset({"function", "method"})
_GRAPH_CALLABLE_KINDS = frozenset({"backend_function", "frontend_api_call"})
_CONTAINER_KINDS = frozenset({"file", "component", "frontend_component", "frontend_module"})


def canonicalize_entities(
    project_id: str,
    lanes: list[LaneResult],
    details_by_lane: dict[str, dict[str, dict]],
    *,
    scope: RecallRepoScope | None = None,
) -> tuple[list[LaneResult], dict[str, dict]]:
    """用当前 CodeGraph 唯一节点统一 lane ref；无法证明时保留原 ref。"""
    aliases: dict[str, str] = {}
    canonical_details: dict[str, dict] = {}
    dbs = project_codegraph_dbs(project_id)
    if scope is not None:
        dbs = [(spec, db) for spec, db in dbs if spec.tag == scope.tag]
    for spec, db_path in dbs:
        try:
            from codev_platform.web.integrations.codegraph_client import CodegraphClient

            with CodegraphClient(db_path=db_path) as codegraph:
                for lane, lane_details in details_by_lane.items():
                    for ref, detail in lane_details.items():
                        local_file = _file_for_spec(detail.get("file"), spec.tag, spec.is_main)
                        if local_file is None:
                            continue
                        node = _resolve_node(codegraph, lane, ref, detail, local_file, spec.tag)
                        if node is None:
                            continue
                        canonical_ref = spec.local_ref(str(node["id"]))
                        aliases[ref] = canonical_ref
                        canonical_details[canonical_ref] = _node_detail(spec, node)
        except Exception as exc:  # noqa: BLE001 - 归一化增强失败不应丢召回结果
            logger.warning(
                "[recall] entity identity unavailable for repo=%s: %s",
                spec.tag or "main",
                type(exc).__name__,
            )

    normalized_lanes = [
        LaneResult(lane.lane, _remap_refs(lane.ranked, aliases))
        for lane in lanes
    ]
    details: dict[str, dict] = {}
    for lane in lanes:
        for ref, detail in details_by_lane.get(lane.lane, {}).items():
            canonical_ref = aliases.get(ref, ref)
            details.setdefault(canonical_ref, canonical_details.get(canonical_ref, detail))
    details.update(canonical_details)
    return normalized_lanes, details


def _resolve_node(codegraph, lane: str, ref: str, detail: dict, file_path: str, tag: str):
    kind = str(detail.get("kind") or "").lower()
    node = None
    if lane in {"codegraph", "vector"}:
        ref_tag, local_ref = split_repo_tag(ref)
        if (ref_tag or "") == tag:
            node = codegraph.node(local_ref)
    if node is not None:
        if str(node.get("kind") or "").lower() == "file":
            return codegraph.preferred_container(file_path) or node
        return node
    if kind in _CALLABLE_KINDS:
        return codegraph.unique_node_at(file_path, str(detail.get("name") or ""), [kind])
    if kind in _GRAPH_CALLABLE_KINDS:
        return codegraph.unique_node_at(
            file_path,
            str(detail.get("name") or ""),
            sorted(_CALLABLE_KINDS),
        )
    if kind in _CONTAINER_KINDS:
        return codegraph.preferred_container(file_path)
    return None


def _file_for_spec(value: object, tag: str, is_main: bool) -> str | None:
    if not value:
        return None
    file_tag, local = split_repo_tag(str(value).replace("\\", "/"))
    if file_tag is None:
        return local if is_main else None
    return local if file_tag == tag else None


def _node_detail(spec, node: dict) -> dict:
    return {
        "name": node.get("name"),
        "kind": node.get("kind"),
        "file": spec.local_file(node.get("filePath")),
        "line": node.get("startLine"),
        "qualified_name": node.get("qualifiedName"),
        "signature": node.get("signature"),
        "language": node.get("language"),
    }


def _remap_refs(refs: list[str], aliases: dict[str, str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for ref in refs:
        canonical = aliases.get(ref, ref)
        if canonical not in seen:
            seen.add(canonical)
            out.append(canonical)
    return out


__all__ = ["canonicalize_entities"]
