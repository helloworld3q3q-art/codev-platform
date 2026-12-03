"""精确 trace 的索引驱动惰性邻接。"""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from codev_platform.codegraph.interface_dispatch import interface_dispatch_targets_many


_QUERY_CHUNK = 400


class TraceAdjacency:
    """按 BFS 实际访问的节点读取 ``calls`` 与接口分派边，并缓存查询结果。"""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._cache: dict[str, tuple[str, ...]] = {}
        self.dispatch_edges: set[tuple[str, str]] = set()

    def neighbors(self, node_id: str) -> tuple[str, ...]:
        self.load([node_id])
        return self._cache.get(node_id, ())

    def load(self, node_ids: Iterable[str]) -> None:
        missing = [
            node_id
            for node_id in dict.fromkeys(str(value) for value in node_ids if value)
            if node_id not in self._cache
        ]
        if not missing:
            return

        calls: dict[str, list[str]] = {node_id: [] for node_id in missing}
        for chunk in _chunks(missing):
            placeholders = ",".join("?" for _ in chunk)
            for source, target in self._conn.execute(
                "SELECT source, target FROM edges "
                f"WHERE source IN ({placeholders}) AND kind = 'calls' "
                "ORDER BY source, target",
                chunk,
            ):
                if source is not None and target is not None:
                    calls[str(source)].append(str(target))

        dispatch = interface_dispatch_targets_many(self._conn, missing)
        for source in missing:
            ordered = list(dict.fromkeys([*calls[source], *dispatch.get(source, ())]))
            self._cache[source] = tuple(ordered)
            self.dispatch_edges.update(
                (source, target)
                for target in dispatch.get(source, ())
                if target not in calls[source]
            )


def _chunks(values: list[str]):
    for index in range(0, len(values), _QUERY_CHUNK):
        yield values[index:index + _QUERY_CHUNK]


__all__ = ["TraceAdjacency"]
