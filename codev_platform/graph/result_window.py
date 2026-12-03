"""统一图谱查询结果的结构化筛选与有界投影。"""
from __future__ import annotations

from collections.abc import Iterable


_LAYERS = ("frontend", "backend", "database", "other")
_MAX_RESULT_LIMIT = 200
_MAX_GRAPH_DEPTH = 10


def bounded_depth(value: int) -> int:
    """校验调用方提供的遍历深度。"""
    try:
        depth = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("max_depth 必须是整数") from exc
    if depth < 1 or depth > _MAX_GRAPH_DEPTH:
        raise ValueError(f"max_depth 必须在 1..{_MAX_GRAPH_DEPTH} 之间")
    return depth


def window_grouped_result(
    grouped: dict,
    *,
    layers: Iterable[str] | None = None,
    kinds: Iterable[str] | None = None,
    limit: int | None = None,
) -> dict:
    """对已分层结果做稳定筛选和全局限量，并保留完整计数证据。"""
    selected_layers = _normalize_layers(layers)
    selected_kinds = _normalize_kinds(kinds)
    bounded_limit = _bounded_limit(limit)
    available = [
        item
        for layer in _LAYERS
        for item in grouped.get("byLayer", {}).get(layer, ())
    ]
    matched = [
        item
        for item in available
        if (selected_layers is None or item.get("layer") in selected_layers)
        and (selected_kinds is None or item.get("kind") in selected_kinds)
    ]
    layer_order = {layer: index for index, layer in enumerate(_LAYERS)}
    matched.sort(
        key=lambda item: (
            int(item.get("depth") or 0),
            layer_order.get(str(item.get("layer")), len(_LAYERS)),
            str(item.get("id") or ""),
        )
    )
    returned = matched if bounded_limit is None else matched[:bounded_limit]
    by_layer: dict[str, list[dict]] = {layer: [] for layer in _LAYERS}
    certain = 0
    for item in returned:
        layer = str(item.get("layer") or "other")
        by_layer[layer if layer in by_layer else "other"].append(item)
        if item.get("certain"):
            certain += 1
    compact = {layer: items for layer, items in by_layer.items() if items}
    return {
        "byLayer": compact,
        "counts": {layer: len(items) for layer, items in compact.items()},
        "total": len(returned),
        "certainCount": certain,
        "candidateCount": len(returned) - certain,
        "availableTotal": len(available),
        "matchedTotal": len(matched),
        "truncated": len(returned) < len(matched),
        "window": {
            "layers": sorted(selected_layers) if selected_layers is not None else None,
            "kinds": sorted(selected_kinds) if selected_kinds is not None else None,
            "limit": bounded_limit,
        },
    }


def _normalize_layers(values: Iterable[str] | None) -> frozenset[str] | None:
    if values is None:
        return None
    if isinstance(values, (str, bytes)):
        raise ValueError("layers 必须是数组")
    normalized = frozenset(str(value).strip().lower() for value in values if str(value).strip())
    invalid = sorted(normalized.difference(_LAYERS))
    if invalid:
        raise ValueError(f"layers 包含未知值: {', '.join(invalid)}")
    return normalized


def _normalize_kinds(values: Iterable[str] | None) -> frozenset[str] | None:
    if values is None:
        return None
    if isinstance(values, (str, bytes)):
        raise ValueError("kinds 必须是数组")
    return frozenset(str(value).strip() for value in values if str(value).strip())


def _bounded_limit(value: int | None) -> int | None:
    if value is None:
        return None
    try:
        limit = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit 必须是整数") from exc
    if limit < 1 or limit > _MAX_RESULT_LIMIT:
        raise ValueError(f"limit 必须在 1..{_MAX_RESULT_LIMIT} 之间")
    return limit


__all__ = ["bounded_depth", "window_grouped_result"]
