"""前端源码的测试文件识别与页面分类。"""
from __future__ import annotations

from pathlib import PurePosixPath


_TEST_DIRS = frozenset({"__tests__", "__mocks__", "test", "tests"})
_COMPONENT_DIRS = frozenset({"component", "components", "widgets"})
_PAGE_DIRS = frozenset({"pages", "views"})
_PAGE_SUFFIXES = frozenset({".vue", ".tsx", ".jsx"})
_NEXT_PAGE_FILES = frozenset({"page.tsx", "page.jsx", "page.ts", "page.js"})


def _parts(source: str) -> tuple[str, ...]:
    normalized = str(source or "").replace("\\", "/").strip("/")
    return tuple(part.casefold() for part in PurePosixPath(normalized).parts)


def is_test_source(source: str) -> bool:
    parts = _parts(source)
    if not parts or any(part in _TEST_DIRS for part in parts[:-1]):
        return bool(parts)
    filename = parts[-1]
    return ".spec." in filename or ".test." in filename


def is_frontend_page(source: str) -> bool:
    """按文件语义识别页面，避免把 views 下的配置和测试脚本当页面。"""
    parts = _parts(source)
    if not parts or is_test_source(source):
        return False
    filename = parts[-1]
    if filename in _NEXT_PAGE_FILES and "app" in parts[:-1]:
        return True
    if PurePosixPath(filename).suffix not in _PAGE_SUFFIXES:
        return False

    for index, part in enumerate(parts[:-1]):
        if part not in _PAGE_DIRS:
            continue
        return not any(child in _COMPONENT_DIRS for child in parts[index + 1 : -1])
    return False


__all__ = ["is_frontend_page", "is_test_source"]
