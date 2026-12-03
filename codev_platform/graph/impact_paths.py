"""影响图的最优路径评分算法。

本模块只依赖一个最小图协议，不负责加载 store、解析节点或格式化 MCP 结果。
"""
from __future__ import annotations

import heapq
from typing import Protocol


_MAX_DEPTH = 10
_SRC_WEIGHT: dict[str, float] = {
    "ast": 1.0,
    "framework": 1.0,
    "bridge": 1.0,
    "regex": 0.7,
    "llm": 0.5,
    "manual": 1.0,
}
_SRC_DEFAULT_WEIGHT = 0.85
_KIND_WEIGHT: dict[str, float] = {
    "imports": 0.85,
    "renders": 0.9,
    "mentions": 0.6,
    "relates_to": 0.6,
    "changed_by": 0.7,
}
_KIND_DEFAULT_WEIGHT = 1.0
_DEPTH_DECAY = 0.9
_PATH_MAX_FANOUT = 60
_CROSS_COMMUNITY_PENALTY = 0.8


class PathGraph(Protocol):
    """路径评分所需的最小只读图接口。"""

    nodes: dict
    fwd: dict[str, list[tuple[str, str]]]
    rev: dict[str, list[tuple[str, str]]]
    edge_attr: dict[tuple[str, str, str], dict]
    community: dict[str, str]


def community_factor(community: dict[str, str], a_id: str, b_id: str) -> float:
    """同社区或缺数据不惩罚，跨社区使用小于等于 1 的稳定因子。"""
    if not community:
        return 1.0
    ca, cb = community.get(a_id), community.get(b_id)
    if ca is None or cb is None or ca == cb:
        return 1.0
    return _CROSS_COMMUNITY_PENALTY


def edge_quality(attr: dict, kind: str) -> float:
    """计算置信度、解析来源与关系强度共同构成的单边质量。"""
    confidence = attr.get("confidence")
    confidence = 1.0 if confidence is None else confidence
    source_weight = _SRC_WEIGHT.get(attr.get("src"), _SRC_DEFAULT_WEIGHT)
    kind_weight = _KIND_WEIGHT.get(kind, _KIND_DEFAULT_WEIGHT)
    return confidence * source_weight * kind_weight


def best_paths(
    graph: PathGraph,
    start_id: str,
    *,
    reverse: bool,
    max_depth: int = _MAX_DEPTH,
) -> dict[str, tuple[float, list]]:
    """用最大乘积 Dijkstra 为每个可达节点保留一条最优路径。"""
    adjacency = graph.rev if reverse else graph.fwd
    best: dict[str, tuple[float, list]] = {start_id: (1.0, [])}
    heap: list[tuple[float, int, str]] = [(-1.0, 0, start_id)]
    done: set[str] = set()
    while heap:
        neg_score, depth, node_id = heapq.heappop(heap)
        if node_id in done:
            continue
        done.add(node_id)
        if depth >= max_depth:
            continue
        score = -neg_score
        for neighbor, kind in adjacency.get(node_id, ())[:_PATH_MAX_FANOUT]:
            if neighbor in done or neighbor not in graph.nodes:
                continue
            key = (
                (neighbor, node_id, kind)
                if reverse
                else (node_id, neighbor, kind)
            )
            attr = graph.edge_attr.get(key, {})
            next_score = (
                score
                * edge_quality(attr, kind)
                * community_factor(graph.community, node_id, neighbor)
                * _DEPTH_DECAY
            )
            if neighbor not in best or next_score > best[neighbor][0]:
                best[neighbor] = (
                    next_score,
                    best[node_id][1] + [(neighbor, kind, attr)],
                )
                heapq.heappush(heap, (-next_score, depth + 1, neighbor))
    return best


__all__ = [
    "_CROSS_COMMUNITY_PENALTY",
    "_DEPTH_DECAY",
    "best_paths",
    "community_factor",
    "edge_quality",
]
