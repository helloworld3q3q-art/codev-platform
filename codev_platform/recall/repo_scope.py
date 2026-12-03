"""代码召回的逻辑仓选择器。"""
from __future__ import annotations

from dataclasses import dataclass

from codev_platform.core.repos import RepoSpec, project_repo_specs


@dataclass(frozen=True, slots=True)
class RecallRepoScope:
    """已解析且不向外暴露绝对路径的召回仓范围。"""

    spec: RepoSpec
    label: str

    @property
    def tag(self) -> str:
        return self.spec.tag


def resolve_recall_repo(
    project_id: str,
    selector: str,
    *,
    specs: list[RepoSpec] | None = None,
) -> RecallRepoScope:
    """把 main、repo tag 或来源 project id 唯一解析为 RepoSpec。"""
    value = str(selector or "").strip()
    if not value:
        raise ValueError("repo 不能为空")
    candidates = list(specs) if specs is not None else project_repo_specs(project_id)
    matches = []
    for spec in candidates:
        if value == "main" and spec.is_main:
            matches.append(spec)
        elif value == spec.tag and bool(spec.tag):
            matches.append(spec)
        elif value == spec.source_project_id and spec.source_project_id is not None:
            matches.append(spec)
    unique = {str(spec.root.resolve()): spec for spec in matches}
    if len(unique) != 1:
        labels = _available_labels(candidates)
        available = ", ".join(labels) if labels else "<none>"
        reason = "不唯一" if unique else "未知"
        raise ValueError(f"repo {value!r} {reason}；可用逻辑标签: {available}")
    spec = next(iter(unique.values()))
    return RecallRepoScope(spec=spec, label="main" if spec.is_main else value)


def _available_labels(specs: list[RepoSpec]) -> list[str]:
    labels: list[str] = []
    for spec in specs:
        for label in (
            "main" if spec.is_main else None,
            spec.source_project_id,
            spec.tag or None,
        ):
            if label and label not in labels:
                labels.append(label)
    return labels


__all__ = ["RecallRepoScope", "resolve_recall_repo"]
