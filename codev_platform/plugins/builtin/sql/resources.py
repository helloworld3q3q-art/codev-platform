"""SQL 文件资源声明扫描。

只接受注释中显式声明的资源 Key，不从文件名猜运行时 Key。表读写继续复用 SQL 插件现有的
SQL 访问解析和表节点约定。
"""
from __future__ import annotations

import re

from codev_platform.graph.schema import GraphEdge, GraphNode, NodeKind
from codev_platform.plugins.builtin.sql._common import _emit_table_access
from codev_platform.plugins.builtin.sql.core import _sql_table_access


_RE_RESOURCE_KEY = re.compile(
    r"(?im)^[ \t]*(?:--|//|\#|/\*+|\*)[ \t]*"
    r"(?:注册[ \t]*)?(?:资源[ \t]*)?key[ \t]*[:：=][ \t]*"
    r"(?P<key>[A-Za-z0-9_.:/@-]+)",
)


def has_sql_resource_key(text: str) -> bool:
    return _RE_RESOURCE_KEY.search(text) is not None


def scan_sql_resources(
    sql_srcs: list[tuple[str, str]],
    project_id: str,
    known_tables: set[str],
) -> tuple[list[GraphNode], list[GraphEdge]]:
    """扫描 ``[(relative_path, sql)]``，产资源节点及资源到表的读写边。"""
    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []
    seen_resources: set[str] = set()
    seen_stub: set[str] = set()
    for rel, sql in sql_srcs:
        writes, reads = _sql_table_access(sql)
        for match in _RE_RESOURCE_KEY.finditer(sql):
            key = match.group("key")
            resource_id = f"{project_id}:resource:sql:{rel}:{key}"
            if resource_id in seen_resources:
                continue
            seen_resources.add(resource_id)
            nodes.append(
                GraphNode(
                    id=resource_id,
                    kind=NodeKind.RESOURCE.value,
                    name=key,
                    project_id=project_id,
                    file=rel,
                    line=sql.count("\n", 0, match.start()) + 1,
                    language="sql",
                    meta={
                        "resource_type": "sql",
                        "resource_key": key,
                        "namespace": "",
                        "key_source": "comment",
                    },
                )
            )
            access_nodes, access_edges = _emit_table_access(
                resource_id,
                writes,
                reads,
                project_id,
                known_tables,
                seen_stub,
            )
            nodes.extend(access_nodes)
            edges.extend(access_edges)
    return nodes, edges
