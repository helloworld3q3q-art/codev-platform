from __future__ import annotations

import pytest

from codev_platform.graph.result_window import bounded_depth, window_grouped_result


def _item(node_id: str, layer: str, kind: str, depth: int, *, certain: bool) -> dict:
    return {
        "id": node_id,
        "name": node_id,
        "layer": layer,
        "kind": kind,
        "depth": depth,
        "certain": certain,
    }


def test_window_filters_then_limits_in_depth_order() -> None:
    grouped = {
        "byLayer": {
            "frontend": [_item("page", "frontend", "frontend_component", 1, certain=True)],
            "backend": [
                _item("service", "backend", "backend_function", 3, certain=False),
                _item("endpoint", "backend", "backend_endpoint", 2, certain=True),
            ],
            "database": [_item("table", "database", "db_table", 5, certain=True)],
        },
        "total": 4,
    }

    result = window_grouped_result(
        grouped,
        layers=["backend", "database"],
        kinds=["backend_endpoint", "backend_function", "db_table"],
        limit=2,
    )

    assert result["availableTotal"] == 4
    assert result["matchedTotal"] == 3
    assert result["total"] == 2
    assert result["truncated"] is True
    assert [item["id"] for item in result["byLayer"]["backend"]] == [
        "endpoint",
        "service",
    ]
    assert result["certainCount"] == 1
    assert result["candidateCount"] == 1


def test_window_rejects_unknown_layer_and_unbounded_values() -> None:
    with pytest.raises(ValueError, match="unknown"):
        window_grouped_result({"byLayer": {}}, layers=["unknown"])
    with pytest.raises(ValueError, match="1..200"):
        window_grouped_result({"byLayer": {}}, limit=201)
    with pytest.raises(ValueError, match="1..10"):
        bounded_depth(0)
    with pytest.raises(ValueError, match="数组"):
        window_grouped_result({"byLayer": {}}, layers="backend")
