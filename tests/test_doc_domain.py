"""域标签 opt-in 与过滤装配测试（infer_domain + _build_where domain 子句）。

保证：
- 默认零行为变化（未配置 domain_regex -> ""，不过滤）；
- 捕获组 1 提取域标签；非法正则 fail-safe 忽略；
- 过滤装配：domain 参与 where 子句，"all" 不加子句（向后兼容）。
"""
from __future__ import annotations

import json

import pytest

from codev_platform.chroma import _discover
from codev_platform.chroma._schema import _build_where


@pytest.fixture
def domain_config(tmp_path, monkeypatch):
    """把 index.json 指到临时配置并清空域正则缓存。"""
    cfg = tmp_path / "index.json"

    def apply(content: dict | None):
        if content is None:
            cfg.unlink(missing_ok=True)
        else:
            cfg.write_text(json.dumps(content), encoding="utf-8")
        monkeypatch.setattr(_discover, "_active_index_config", lambda: cfg if cfg.is_file() else None)
        _discover._cached_domain_pattern.cache_clear()
        return cfg

    yield apply
    _discover._cached_domain_pattern.cache_clear()


def test_infer_domain_disabled_by_default(domain_config):
    domain_config(None)
    assert _discover.infer_domain("/mnt/x/01国际订单管理/需求.md") == ""


def test_infer_domain_capture_group(domain_config):
    domain_config({"domain_regex": "occ-product-requirement-documents/([^/]+)/"})
    rel = "/mnt/d/workspace/demo-product-docs/01国际订单管理/国际订单.md"
    assert _discover.infer_domain(rel) == "01国际订单管理"


def test_infer_domain_no_match_returns_empty(domain_config):
    domain_config({"domain_regex": "PRD/([^/]+)/"})
    assert _discover.infer_domain("/mnt/x/其它目录/文档.md") == ""


def test_infer_domain_invalid_regex_fail_safe(domain_config):
    domain_config({"domain_regex": "([unclosed"})
    assert _discover.infer_domain("/x/y/z.md") == ""
    domain_config({"domain_regex": "x" * 500})  # 超长同样忽略
    assert _discover.infer_domain("/x/y/z.md") == ""


def test_build_where_domain_clause():
    where = _build_where("doc", "all", "01国际订单管理")
    assert where == {"$and": [{"category": "doc"}, {"domain": "01国际订单管理"}]}
    # 默认 all 不加子句（零回归）
    assert _build_where("doc", "all") == {"category": "doc"}
    assert _build_where("all", "all", "all") is None
