"""chroma 索引器 —— 文件发现 + 分类 (从 indexer.py 抽出, file-discipline §1)。

discover_files / infer_category / infer_module / _rel_path 等。常量 (PLATFORM_ROOT /
DOC_PATTERNS / EXCLUDE_*) + logger 从 **叶子 _index_config** 取 (不依赖 indexer), 故
`import _discover` 可独立成功, 无 indexer↔_discover 循环 (审计 LOW#1 修复)。
"""
from __future__ import annotations

import functools
import json
import re
from pathlib import Path

from codev_platform.chroma._index_config import (
    PLATFORM_ROOT,
    DOC_PATTERNS,
    EXCLUDE_PARTS,
    EXCLUDE_WHITELIST_SUBPATHS,
    logger,
)

_PROVEN_INDEX_CONFIG_MAX_BYTES = 256 * 1024


# ---- 文件发现 ----

def is_excluded(path: Path) -> bool:
    """命中 archive / node_modules / __pycache__ / target 任一目录则排除;
    archive/incidents/ 白名单豁免(N10:复盘文档需可检索)"""
    rel = str(path).replace("\\", "/")
    for whitelist in EXCLUDE_WHITELIST_SUBPATHS:
        if whitelist in rel:
            return False
    return any(part in EXCLUDE_PARTS for part in path.parts)


def _index_config_candidates() -> list[Path]:
    """Project index config lookup order.

    The order is configurable so deployments can switch agent surfaces without
    code changes. Defaults are Codex first, Claude compatibility second.
    """
    from codev_platform.core.config import list_env_or_config, load_config

    relpaths = list_env_or_config(
        "CODEV_PLATFORM_INDEX_CONFIG_PATHS",
        load_config(),
        "project.index_config_paths",
        (".codex/index.json", ".claude/index.json"),
    )
    return [PLATFORM_ROOT / relpath for relpath in relpaths]


def _active_index_config() -> Path | None:
    return next((path for path in _index_config_candidates() if path.is_file()), None)


def _read_project_index_config(
    cfg: Path | None,
    *,
    strict: bool = False,
) -> tuple[list[str], list[str]]:
    """读项目 index.json (若存在), 返回 (doc_patterns, external_doc_paths).

    - doc_patterns: 相对 PLATFORM_ROOT 的 glob (默认走 DOC_PATTERNS hardcode 列表)
    - external_doc_paths: 跨仓真值源 glob, 支持相对路径 (基于 PLATFORM_ROOT) 或绝对路径
      例(相对, 推荐): "../codev-platform/rules/*.md"  → 跨机器 portable
      例(绝对, 兼容): "/path/to/codev-platform/rules/*.md"  → 机器绑定 (违反 feedback_no_absolute_paths)
    """
    patterns: list[str] = list(DOC_PATTERNS)
    external: list[str] = []
    if cfg is None:
        return patterns, external
    try:
        if strict and cfg.stat().st_size > _PROVEN_INDEX_CONFIG_MAX_BYTES:
            raise ValueError("受证明 index.json 超过大小上限")
        data = json.loads(cfg.read_text(encoding="utf-8"))
        if strict and not isinstance(data, dict):
            raise ValueError("受证明 index.json 根必须是对象")
        if isinstance(data.get("doc_patterns"), list) and data["doc_patterns"]:
            if strict and any(type(item) is not str for item in data["doc_patterns"]):
                raise ValueError("受证明 doc_patterns 只能包含字符串")
            patterns = list(data["doc_patterns"])
            logger.info("loaded %d doc_patterns from %s (override default %d)",
                        len(patterns), cfg, len(DOC_PATTERNS))
        if isinstance(data.get("external_doc_paths"), list):
            if strict and any(type(item) is not str for item in data["external_doc_paths"]):
                raise ValueError("受证明 external_doc_paths 只能包含字符串")
            external = [str(p) for p in data["external_doc_paths"]]
            if external:
                logger.info("loaded %d external_doc_paths from %s", len(external), cfg)
    except (json.JSONDecodeError, OSError) as exc:
        if strict:
            raise ValueError("受证明 index.json 无法解析") from exc
        logger.warning("failed to parse %s: %s, fallback to default", cfg, exc)
    return patterns, external


def _load_project_index_config() -> tuple[list[str], list[str]]:
    """兼容入口；发现路径使用同一个已选配置，避免两次查找产生漂移。"""
    return _read_project_index_config(_active_index_config())


def discover_files() -> list[Path]:
    """按 DOC_PATTERNS glob 全平台 markdown，去重 + 排除黑名单, 含 external_doc_paths 跨仓真值源."""
    import glob as _glob
    from codev_platform.core.repo_input_guard import proven_repo_input_guard

    guard = proven_repo_input_guard()
    config_path = _active_index_config()
    if guard is not None and config_path is not None:
        guard.validate_files((config_path,))
    patterns, external = _read_project_index_config(
        config_path,
        strict=guard is not None,
    )
    if guard is not None:
        seen = {
            path
            for path in guard.match_main_files(patterns)
            if not is_excluded(path.relative_to(PLATFORM_ROOT))
        }
        seen.update(guard.match_external_files(PLATFORM_ROOT, external))
        return sorted(seen)
    seen: set[Path] = set()
    # 本仓 glob (相对 PLATFORM_ROOT)
    for pattern in patterns:
        for p in PLATFORM_ROOT.glob(pattern):
            if not p.is_file():
                continue
            if is_excluded(p.relative_to(PLATFORM_ROOT)):
                continue
            seen.add(p.resolve())
    # 外部 glob (cross-repo 真值源). 相对路径 anchor 到 PLATFORM_ROOT, 绝对路径直用.
    for ext_pattern in external:
        if Path(ext_pattern).is_absolute():
            anchored = ext_pattern
        else:
            anchored = str(PLATFORM_ROOT / ext_pattern)
        for s in _glob.glob(anchored, recursive=True):
            p = Path(s)
            if p.is_file():
                seen.add(p.resolve())
    return sorted(seen)


# ---- metadata 推断 ----

def infer_category(path: str) -> str:
    """路径到分类的映射"""
    p = path.replace("\\", "/")
    # memory 用户偏好优先级最高(2026-05-26),内容紧凑直接召回
    # 注意:相对路径 "docs/memory/xxx.md" 没前导 "/",不能写 "/docs/memory/" in p
    if "docs/memory/" in p:
        return "memory"
    # 工具栈开发流程演化 — 两种布局都认:
    #   业务仓: docs/dev-evolution/{log,incidents,plans}
    #   codev-platform 仓: 顶层 docs/{log,incidents,plans}(plans/roadmap-* 也属 dev_log,
    #   必须早于下方 roadmap->design 规则,否则会被误判成业务 design)
    if "docs/dev-evolution/incidents/" in p or "docs/incidents/" in p:
        return "tooling_incident"
    if "docs/dev-evolution/" in p or "docs/log/" in p or "docs/plans/" in p:
        return "dev_log"
    if "/rules/" in p:
        return "rule"
    # incident 优先级高于 operations(N10):incident-*.md / archive/incidents/ / daily-summary
    if "/archive/incidents/" in p or "/incident-" in p or "daily-summary" in p:
        return "incident"
    if "roadmap" in p or "/architecture/" in p:
        return "design"
    if "/operations/" in p:
        return "operations"
    if "/skills/" in p:
        return "skill"
    if p.endswith("CLAUDE.md") or p.endswith("AGENTS.md"):
        return "claude_md"
    if p.startswith("tools/"):
        return "tool_doc"
    return "doc"


def infer_module(path: str) -> str:
    """子模块归属"""
    p = path.replace("\\", "/")
    if p.startswith("apps/demo-api/"):
        return "demo-api"
    if p.startswith("apps/demo-web/"):
        return "demo-web"
    if p.startswith("web-ui/"):
        return "web-ui"
    if p.startswith("python/demo-pipeline/"):
        return "demo-pipeline"
    return "platform"


_DOMAIN_REGEX_MAX_CHARS = 200


def _load_domain_pattern(cfg: Path | None):
    """独立读取 index.json 的 domain_regex（捕获组 1 = 域标签）。

    与 _read_project_index_config 解耦：后者返回形状是公共契约（二元组），保持不动。
    未配置 / 非法（类型、超长、编译失败）一律忽略并告警（fail-safe，不阻断索引）。
    """
    if cfg is None:
        return None
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
        raw = data.get("domain_regex") if isinstance(data, dict) else None
        if raw is None:
            return None
        if type(raw) is not str or len(raw) > _DOMAIN_REGEX_MAX_CHARS:
            logger.warning("忽略非法 domain_regex（类型/长度）: %s", cfg)
            return None
        return re.compile(raw)
    except (json.JSONDecodeError, OSError, re.error) as exc:
        logger.warning("忽略 domain_regex（%s）: %s", cfg, exc)
        return None


@functools.lru_cache(maxsize=1)
def _cached_domain_pattern(cfg: Path | None):
    return _load_domain_pattern(cfg)


def infer_domain(rel: str) -> str:
    """域标签：index.json 声明 domain_regex 时取捕获组 1；未配置/未命中 -> ""（不参与过滤）。"""
    pattern = _cached_domain_pattern(_active_index_config())
    if pattern is None:
        return ""
    matched = pattern.search(rel.replace("\\", "/"))
    if matched is None:
        return ""
    return (matched.group(1) if matched.lastindex else "") or ""


def _rel_path(f: Path) -> str:
    """文件路径的稳定标识. 本仓内 -> relative_to(PLATFORM_ROOT); 跨仓 external -> 绝对路径 (as posix)."""
    try:
        return f.relative_to(PLATFORM_ROOT).as_posix()
    except ValueError:
        return f.as_posix()
