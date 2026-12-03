"""Regression tests for reindex scope pattern matching.

Bug context: reindex scope must be project-name-free by default so a brand-new
project works with zero meta config. Each project EXTENDS the generic defaults
via meta.health.reindex_*_patterns (single source of truth), it does not replace
them.
"""
from __future__ import annotations

import pytest

import codev_platform.ops._common as common


# Simulated demo-app meta.health: declares extra codegraph patterns.
DEMO_APP_HEALTH = {
    "reindex_codegraph_patterns": [
        r"python/.*\.py$",
    ],
}


def _scope_of(path: str, health: dict) -> set[str]:
    """Return the set of scopes a path matches."""
    pats = common.reindex_patterns(health)
    return {scope for scope, plist in pats.items() if common.matches_any(path, plist)}


def test_py_matches_codegraph_when_declared():
    assert "codegraph" in _scope_of("python/demo_pipeline/foo.py", DEMO_APP_HEALTH)


def test_docs_md_matches_doc_via_generic_default():
    # no meta needed: docs/*.md is a generic default
    assert "doc" in _scope_of("docs/architecture/plan.md", {})


def test_apps_src_java_matches_codegraph_via_generic_default():
    # zero-config new project: apps/<x>/src/*.java hits generic codegraph default
    assert "codegraph" in _scope_of("apps/whatever/src/Foo.java", {})


def test_apps_src_tsx_matches_codegraph_via_generic_default():
    assert "codegraph" in _scope_of("apps/web/src/pages/Index.tsx", {})


@pytest.mark.parametrize(
    "path",
    [
        "src/main/java/OrderService.java",
        "src/index.js",
        "src/components/OrderForm.jsx",
        "src/jobs/reindex.py",
        "src/api/order.ts",
        "src/pages/OrderList.tsx",
        "src/views/OrderList.vue",
    ],
)
def test_root_src_supported_languages_match_codegraph_by_default(path: str):
    assert "codegraph" in _scope_of(path, {})


@pytest.mark.parametrize(
    "path",
    [
        "apps/web/src/index.js",
        "apps/web/src/components/OrderForm.jsx",
        "apps/worker/src/jobs/reindex.py",
        "apps/web/src/views/OrderList.vue",
    ],
)
def test_apps_src_supported_languages_match_codegraph_by_default(path: str):
    assert "codegraph" in _scope_of(path, {})


@pytest.mark.parametrize(
    "path",
    [
        "node_modules/pkg/src/index.ts",
        "dist/src/index.ts",
        "source/index.ts",
        "src/assets/logo.svg",
    ],
)
def test_generic_codegraph_patterns_do_not_match_nested_or_non_source_paths(path: str):
    assert "codegraph" not in _scope_of(path, {})


def test_claude_md_matches_doc_via_generic_default():
    assert "doc" in _scope_of("CLAUDE.md", {})


def test_codex_rules_match_doc_via_generic_default():
    assert "doc" in _scope_of(".codex/rules/workflow.md", {})


def test_web_ui_codex_rules_match_doc_via_generic_default():
    assert "doc" in _scope_of("web-ui/.codex/rules/code-quality.md", {})


def test_agents_md_matches_doc_via_generic_default():
    assert "doc" in _scope_of("web-ui/AGENTS.md", {})


def test_random_txt_matches_nothing():
    assert _scope_of("random.txt", DEMO_APP_HEALTH) == set()


def test_random_txt_matches_nothing_empty_health():
    assert _scope_of("notes/random.txt", {}) == set()


def test_defaults_extended_not_replaced():
    # project codegraph extra is APPENDED to the generic default list (not replacing)
    pats = common.reindex_patterns(DEMO_APP_HEALTH)
    assert r"python/.*\.py$" in pats["codegraph"]
    # generic doc/codegraph defaults survive even with project extras present
    for d in common.DEFAULT_DOC_PATTERNS:
        assert d in pats["doc"]
    for d in common.DEFAULT_CODEGRAPH_PATTERNS:
        assert d in pats["codegraph"]


def test_backslash_paths_normalized():
    # Windows-style separators must still match the forward-slash patterns
    assert "doc" in _scope_of(r"docs\architecture\plan.md", {})
