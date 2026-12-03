"""Direction-aware graph traversal with explicit candidate propagation."""
from __future__ import annotations

from collections import deque
from collections.abc import Callable
from typing import Protocol

from codev_platform.graph.schema import GraphNode

EdgeFilter = Callable[[str, str, str, int], bool]
TraversalResult = tuple[GraphNode, int, str, dict]
CandidateState = tuple[float, str | None, str | None, str]
PROPAGATE_CANDIDATE = "propagate_candidate"


class TraversalGraph(Protocol):
    """Minimal graph view required by ``traverse``."""

    nodes: dict[str, GraphNode]
    fwd: dict[str, list[tuple[str, str]]]
    rev: dict[str, list[tuple[str, str]]]
    edge_attr: dict[tuple[str, str, str], dict]


def _confidence(attr: dict) -> float:
    value = attr.get("confidence")
    return 1.0 if value is None else value


def _next_candidate(current: CandidateState | None, edge_attr: dict) -> CandidateState | None:
    reason = edge_attr.get(PROPAGATE_CANDIDATE)
    if not isinstance(reason, str) or not reason:
        return current
    candidate = (
        _confidence(edge_attr),
        edge_attr.get("src"),
        edge_attr.get("parser"),
        reason,
    )
    if current is None or candidate[0] < current[0]:
        return candidate
    return current


def _result_attr(edge_attr: dict, candidate: CandidateState | None) -> dict:
    attr = {key: value for key, value in edge_attr.items() if key != PROPAGATE_CANDIDATE}
    if candidate is None:
        return attr
    confidence, source, parser, reason = candidate
    if confidence < _confidence(edge_attr):
        attr["confidence"] = confidence
        if source is None:
            attr.pop("src", None)
        else:
            attr["src"] = source
        if parser is None:
            attr.pop("parser", None)
        else:
            attr["parser"] = parser
    attr["candidate_reason"] = reason
    return attr


def traverse(
    graph: TraversalGraph,
    start_id: str,
    *,
    reverse: bool,
    max_depth: int,
    edge_filter: EdgeFilter | None = None,
) -> list[TraversalResult]:
    """Run BFS and keep the least speculative shortest path to each node.

    Confidence normally describes the direct incoming edge, preserving the
    public impact contract. Only an edge explicitly marked with
    ``PROPAGATE_CANDIDATE`` carries candidate status to downstream nodes.
    """
    adjacency = graph.rev if reverse else graph.fwd
    best: dict[str, tuple[int, float]] = {start_id: (0, 1.0)}
    reached: dict[str, TraversalResult] = {}
    queue: deque[tuple[str, int, CandidateState | None]] = deque([
        (start_id, 0, None),
    ])
    while queue:
        node_id, depth, candidate = queue.popleft()
        score = 1.0 if candidate is None else candidate[0]
        if best.get(node_id) != (depth, score):
            continue
        if depth >= max_depth:
            continue
        for neighbor, kind in adjacency.get(node_id, ()):
            if edge_filter is not None and not edge_filter(node_id, neighbor, kind, depth):
                continue
            key = (
                (neighbor, node_id, kind)
                if reverse
                else (node_id, neighbor, kind)
            )
            edge_attr = graph.edge_attr.get(key, {})
            next_candidate = _next_candidate(candidate, edge_attr)
            next_score = 1.0 if next_candidate is None else next_candidate[0]
            next_depth = depth + 1
            previous = best.get(neighbor)
            if previous is not None and (
                previous[0] < next_depth
                or (previous[0] == next_depth and previous[1] >= next_score)
            ):
                continue

            best[neighbor] = (next_depth, next_score)
            node = graph.nodes.get(neighbor)
            if node is not None:
                reached[neighbor] = (
                    node,
                    next_depth,
                    kind,
                    _result_attr(edge_attr, next_candidate),
                )
            queue.append((neighbor, next_depth, next_candidate))
    return list(reached.values())
