"""影响查询结果的人类可读报告投影。"""
from __future__ import annotations


def build_impact_report(node_ref: str, result: dict) -> dict:
    """把 ``find_impact`` 的结构化结果转换成报告，不访问 store。"""
    if not result["found"]:
        ambiguous = result.get("ambiguous", [])
        if ambiguous:
            summary = (
                f"节点名 '{node_ref}' 有 {len(ambiguous)} 个同名候选, "
                "请用 id 指定 (见 ambiguous)"
            )
        else:
            summary = f"未找到节点: {node_ref}"
        return {
            "found": False,
            "ref": node_ref,
            "summary": summary,
            "ambiguous": ambiguous,
        }

    target = result["target"]
    impact = result["impact"]
    counts = impact["counts"]
    total = impact["total"]
    certain_count = impact.get("certainCount", total)
    candidate_count = impact.get("candidateCount", 0)
    layers = [
        layer
        for layer in ("frontend", "backend", "database")
        if counts.get(layer)
    ]

    lines = [
        f"改动 **{target['name']}** ({target['kind']} / {target['layer']} 层) 的跨层影响:"
    ]
    if total == 0:
        lines.append("- 无下游依赖 (孤立节点或叶子, 改动影响面局限本身)。")
    else:
        for layer in ("frontend", "backend", "database"):
            items = impact["byLayer"].get(layer)
            if not items:
                continue
            names = sorted({item["name"] for item in items})
            preview = ", ".join(names[:10]) + (" ..." if len(names) > 10 else "")
            lines.append(f"- {layer} 层 {len(items)} 个受影响: {preview}")
        lines.append(
            f"- 其中 确定依赖 {certain_count}(高置信结构边) / 候选 {candidate_count}"
            "(低置信或名称启发式推断, 需人工确认)"
        )

    if "frontend" in layers and len(layers) >= 2:
        risk = "high"
    elif total > 0:
        risk = "medium"
    else:
        risk = "low"
    lines.append(f"\n风险: **{risk}** (跨 {len(layers)} 层: {', '.join(layers) or '无'})")

    return {
        "found": True,
        "target": target,
        "impact": impact,
        "risk": risk,
        "layersAffected": layers,
        "total": total,
        "certainCount": certain_count,
        "candidateCount": candidate_count,
        "certainOnly": result.get("certainOnly", False),
        "summary": "\n".join(lines),
    }


__all__ = ["build_impact_report"]
