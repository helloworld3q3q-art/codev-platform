"""路径限定 ``codegraph_trace`` 的精确只读执行器。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from codev_platform.codegraph.trace_adjacency import TraceAdjacency
from codev_platform.codegraph.trace_resolution import ExactTraceSelection, TraceNodeRef


_MAX_HOPS = 7
_MAX_VISITED = 20_000
_MAX_BODY_LINES = 80
_MAX_BODY_CHARS = 6_000
_MAX_OUTPUT_CHARS = 30_000
_MAX_CALLEES = 20


def render_exact_trace(repo: Path, selection: ExactTraceSelection) -> str:
    """按已消歧节点 ID 查 ``calls`` 最短路径并返回可审计源码证据。"""
    db = repo / ".codegraph" / "codegraph.db"
    conn = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        adjacency = TraceAdjacency(conn)
        path_ids = _shortest_path(adjacency, selection.source.id, selection.target.id)
        has_path = path_ids is not None
        if path_ids is None:
            nodes = [selection.source, selection.target]
            heading = (
                "No static `calls` path exists between the two exact qualified symbols. "
                "This can mean a missing static edge or dynamic dispatch; it is not, by "
                "itself, proof of dynamic dispatch."
            )
        else:
            loaded = _load_nodes(conn, path_ids)
            nodes = [loaded[node_id] for node_id in path_ids]
            heading = f"## Exact Call Path ({len(nodes)} symbols)"
        callees = _load_nodes(conn, list(adjacency.neighbors(selection.target.id))[:_MAX_CALLEES])
        dispatch_edges = adjacency.dispatch_edges
    finally:
        conn.close()

    lines = [heading, ""]
    for index, node in enumerate(nodes, start=1):
        if index > 1:
            pair = (nodes[index - 2].id, node.id)
            if not has_path:
                relation = "`no static calls path`"
            elif pair in dispatch_edges:
                relation = "`interface dispatch (implements + contains)`"
            else:
                relation = "`calls`"
            lines.extend([relation, ""])
        lines.extend(_format_node(repo, node, index=index))
    if callees:
        lines.extend(["## Destination Callees", ""])
        for node in callees.values():
            lines.append(f"- `{node.name}` ({node.kind}) at `{_location(node)}`")
    rendered = "\n".join(lines).rstrip()
    if len(rendered) > _MAX_OUTPUT_CHARS:
        return rendered[:_MAX_OUTPUT_CHARS].rstrip() + "\n\n... (output truncated)"
    return rendered


def _shortest_path(
    adjacency: TraceAdjacency,
    source: str,
    target: str,
) -> list[str] | None:
    if source == target:
        return [source]
    parents: dict[str, str | None] = {source: None}
    frontier = [source]
    for _depth in range(_MAX_HOPS):
        adjacency.load(frontier)
        next_frontier: list[str] = []
        for node_id in frontier:
            for child in adjacency.neighbors(node_id):
                if child in parents:
                    continue
                if len(parents) >= _MAX_VISITED:
                    return None
                parents[child] = node_id
                if child == target:
                    return _restore_path(parents, target)
                next_frontier.append(child)
        if not next_frontier:
            break
        frontier = next_frontier
    return None


def _restore_path(parents: dict[str, str | None], target: str) -> list[str]:
    path = [target]
    while (parent := parents[path[-1]]) is not None:
        path.append(parent)
    path.reverse()
    return path


def _load_nodes(conn, node_ids: list[str]) -> dict[str, TraceNodeRef]:
    if not node_ids:
        return {}
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(nodes)")}
    end_line = "end_line" if "end_line" in columns else "start_line"
    signature = "signature" if "signature" in columns else "NULL"
    placeholders = ",".join("?" for _ in node_ids)
    rows = conn.execute(
        "SELECT id, kind, name, file_path, start_line, "
        f"{end_line}, {signature} FROM nodes WHERE id IN ({placeholders})",
        node_ids,
    ).fetchall()
    result: dict[str, TraceNodeRef] = {}
    for row in rows:
        node = TraceNodeRef(
            id=str(row[0]),
            kind=str(row[1]),
            name=str(row[2]),
            file=str(row[3] or ""),
            line=int(row[4]) if row[4] is not None else None,
            end_line=int(row[5]) if row[5] is not None else None,
            signature=str(row[6]) if row[6] is not None else None,
        )
        result[node.id] = node
    return {node_id: result[node_id] for node_id in node_ids if node_id in result}


def _format_node(repo: Path, node: TraceNodeRef, *, index: int) -> list[str]:
    lines = [f"### {index}. `{node.name}` ({node.kind})", "", f"`{_location(node)}`"]
    if node.signature:
        lines.extend(["", f"Signature: `{node.signature}`"])
    lines.extend(["", f"Node ID: `{node.id}`"])
    body = _source_body(repo, node)
    if body:
        lines.extend(["", f"```{_language(node.file)}", body, "```", ""])
    else:
        lines.append("")
    return lines


def _source_body(repo: Path, node: TraceNodeRef) -> str:
    if not node.file or node.line is None:
        return ""
    root = repo.resolve()
    source = (root / node.file).resolve()
    if not source.is_relative_to(root) or not source.is_file():
        return ""
    try:
        lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    start = max(1, node.line)
    end = max(start, node.end_line or start)
    end = min(end, start + _MAX_BODY_LINES - 1, len(lines))
    body = "\n".join(
        f"{line_no:>6}\t{lines[line_no - 1]}" for line_no in range(start, end + 1)
    )
    return body[:_MAX_BODY_CHARS]


def _location(node: TraceNodeRef) -> str:
    return f"{node.file}:{node.line}" if node.line is not None else node.file


def _language(file_path: str) -> str:
    return {
        ".java": "java",
        ".js": "javascript",
        ".jsx": "jsx",
        ".py": "python",
        ".ts": "typescript",
        ".tsx": "tsx",
        ".vue": "vue",
    }.get(Path(file_path).suffix.lower(), "text")


__all__ = ["render_exact_trace"]
