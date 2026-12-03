"""基于统一图谱 resource 节点的受限源码读取服务。"""
from __future__ import annotations

from pathlib import Path, PurePosixPath

from codev_platform.core.repos import RepoSpec, project_repo_specs, split_repo_tag
from codev_platform.graph.schema import GraphNode, NodeKind, dedup_nodes_by_id


_DEFAULT_LINE_COUNT = 120
_MAX_LINE_COUNT = 240
_MAX_OUTPUT_CHARS = 20_000
_RESOURCE_FORMATS = {
    "sql": {"extensions": frozenset({".sql"}), "language": "sql"},
}


class ResourceContentError(ValueError):
    """资源已定位但不满足安全读取约束。"""


def get_resource_content(
    store,
    project_id: str,
    resource_ref: str,
    *,
    start_line: int | None = None,
    line_count: int = _DEFAULT_LINE_COUNT,
    repo_specs: list[RepoSpec] | None = None,
) -> dict:
    """读取已建模 resource 的有限源码窗口，不接受任意文件路径。"""
    nodes = [
        node
        for node in dedup_nodes_by_id(store.load_graph(project_id).nodes)
        if node.kind == NodeKind.RESOURCE.value
    ]
    node, ambiguous = _resolve_resource(nodes, resource_ref)
    if node is None:
        return {
            "found": False,
            "resourceRef": resource_ref,
            "ambiguous": [_resource_brief(item) for item in ambiguous],
        }

    count = _bounded_line_count(line_count)
    specs = list(repo_specs) if repo_specs is not None else project_repo_specs(project_id)
    spec, source = _resolve_source(node, specs)
    lines = _read_lines(source)
    first = _start_line(start_line, node, len(lines))
    rendered, last, chars_truncated = _render_window(lines, first, count)
    truncated = chars_truncated or last < len(lines)
    result = {
        "found": True,
        "resource": _resource_brief(node),
        "repo": _repo_label(spec),
        "language": _resource_language(node),
        "content": rendered,
        "startLine": first,
        "endLine": last,
        "lineCount": max(0, last - first + 1),
        "totalLines": len(lines),
        "truncated": truncated,
    }
    if truncated and last < len(lines):
        result["nextStartLine"] = last + 1
    return result


def _resolve_resource(
    nodes: list[GraphNode], resource_ref: str
) -> tuple[GraphNode | None, list[GraphNode]]:
    ref = str(resource_ref or "").strip()
    if not ref:
        raise ResourceContentError("resource 不能为空")
    exact = [node for node in nodes if node.id == ref]
    if len(exact) == 1:
        return exact[0], []
    normalized = ref.replace("\\", "/").lower()
    matches = []
    for node in nodes:
        meta = node.meta or {}
        candidates = {
            str(node.name or "").lower(),
            str(meta.get("resource_key") or "").lower(),
            str(node.file or "").replace("\\", "/").lower(),
        }
        if normalized in candidates:
            matches.append(node)
    if len(matches) == 1:
        return matches[0], []
    return None, matches


def _resolve_source(node: GraphNode, specs: list[RepoSpec]) -> tuple[RepoSpec, Path]:
    if not node.file:
        raise ResourceContentError("resource 节点没有源码文件")
    resource_type = str((node.meta or {}).get("resource_type") or "").lower()
    format_policy = _RESOURCE_FORMATS.get(resource_type)
    if format_policy is None:
        raise ResourceContentError(f"resource 类型 {resource_type or '<empty>'!r} 不支持正文读取")

    file_tag, local_file = split_repo_tag(node.file)
    metadata_tag = str((node.meta or {}).get("repo_tag") or "")
    if file_tag is not None and metadata_tag and file_tag != metadata_tag:
        raise ResourceContentError("resource 的仓标签不一致")
    wanted_tag = file_tag if file_tag is not None else metadata_tag
    matching_specs = [spec for spec in specs if spec.tag == wanted_tag]
    if len(matching_specs) != 1:
        raise ResourceContentError("resource 对应的项目仓不可用或不唯一")
    spec = matching_specs[0]

    normalized = str(local_file).replace("\\", "/")
    pure = PurePosixPath(normalized)
    if (
        not normalized
        or normalized.startswith("/")
        or any(part in {"", ".", ".."} for part in pure.parts)
        or (pure.parts and pure.parts[0].endswith(":"))
    ):
        raise ResourceContentError("resource 文件路径无效")
    if Path(normalized).suffix.lower() not in format_policy["extensions"]:
        raise ResourceContentError("resource 文件扩展名与资源类型不匹配")

    root = spec.root.resolve()
    source = root.joinpath(*pure.parts).resolve()
    if not source.is_relative_to(root):
        raise ResourceContentError("resource 文件越出项目仓边界")
    if not source.is_file():
        raise ResourceContentError("resource 源码文件不存在")
    return spec, source


def _bounded_line_count(value: int) -> int:
    try:
        count = int(value)
    except (TypeError, ValueError) as exc:
        raise ResourceContentError("line_count 必须是整数") from exc
    if count < 1 or count > _MAX_LINE_COUNT:
        raise ResourceContentError(f"line_count 必须在 1..{_MAX_LINE_COUNT} 之间")
    return count


def _start_line(value: int | None, node: GraphNode, total_lines: int) -> int:
    raw = (node.line or 1) if value is None else value
    try:
        start = int(raw)
    except (TypeError, ValueError) as exc:
        raise ResourceContentError("start_line 必须是整数") from exc
    if start < 1:
        raise ResourceContentError("start_line 必须大于等于 1")
    return min(start, max(1, total_lines))


def _read_lines(source: Path) -> list[str]:
    try:
        return source.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise ResourceContentError("resource 源码文件暂不可读") from exc


def _render_window(lines: list[str], start: int, count: int) -> tuple[str, int, bool]:
    if not lines:
        return "", 0, False
    output: list[str] = []
    chars = 0
    last = start - 1
    chars_truncated = False
    for line_number in range(start, min(len(lines), start + count - 1) + 1):
        rendered = f"{line_number:>6}\t{lines[line_number - 1]}"
        separator = 1 if output else 0
        remaining = _MAX_OUTPUT_CHARS - chars - separator
        if remaining <= 0:
            chars_truncated = True
            break
        if len(rendered) > remaining:
            output.append(rendered[:remaining])
            last = line_number
            chars_truncated = True
            break
        output.append(rendered)
        chars += len(rendered) + separator
        last = line_number
    return "\n".join(output), last, chars_truncated


def _resource_language(node: GraphNode) -> str:
    resource_type = str((node.meta or {}).get("resource_type") or "").lower()
    return str(_RESOURCE_FORMATS[resource_type]["language"])


def _repo_label(spec: RepoSpec) -> str:
    if spec.is_main:
        return "main"
    return spec.source_project_id or spec.tag


def _resource_brief(node: GraphNode) -> dict:
    return {
        "id": node.id,
        "name": node.name,
        "file": node.file,
        "line": node.line,
        "resourceType": (node.meta or {}).get("resource_type"),
        "resourceKey": (node.meta or {}).get("resource_key"),
    }


__all__ = ["ResourceContentError", "get_resource_content"]
