"""codegraph 结果提质契约测试（块级去重 / file 沉底 / 零命中盲区警示）。

样例取自 2026-12-03 活体探测实录（codegraph 1.28.1，useOrderDetailEditor 查询）。
"""
from __future__ import annotations

from codev_platform.codegraph.result_polish import (
    append_no_hit_caveat,
    polish_result_text,
)

_SAMPLE = """## Search Results (3 found)

### useOrderDetailEditor (function)
src/views/orders/order/components/OrderDetailEditor/useOrderDetailEditor.ts:14
`(
  options: UseOrderDetailEditorOptions<TRow>
)`

### useOrderDetailEditor (function)
src/views/orders/order/components/OrderDetailEditor/useOrderDetailEditor.ts:14
`(
  options: UseOrderDetailEditorOptions<TRow>
)`

### useOrderDetailEditor (function)
src/views/custom/orders/other/useOrderDetailEditor.ts:7
`(): boolean`

### OrderDetailEditor (file)
src/views/orders/order/components/OrderDetailEditor/useOrderDetailEditor.ts
"""


def test_duplicate_blocks_collapse_same_name_kind_location():
    out = polish_result_text(_SAMPLE)
    # 同 (name, kind, location) 折叠为一块
    assert out.count(
        "### useOrderDetailEditor (function)\nsrc/views/orders/order/components/"
        "OrderDetailEditor/useOrderDetailEditor.ts:14"
    ) == 1
    # 同名不同位置 = 真实两个定义，保留
    assert "src/views/custom/orders/other/useOrderDetailEditor.ts:7" in out


def test_file_kind_sinks_to_bottom_without_losing_relevance_order():
    out = polish_result_text(_SAMPLE)
    blocks = [line for line in out.splitlines() if line.startswith("### ")]
    assert blocks[-1].endswith("(file)")
    assert blocks[0].startswith("### useOrderDetailEditor")
    assert blocks[1].startswith("### useOrderDetailEditor")  # 相关序保持


def test_json_passthrough_untouched():
    sep = '{"repo": "demo-web", "separator": true}'
    assert polish_result_text(sep) == sep
    err = '{"error": "CodeGraph 后端执行失败", "code": "upstream_unavailable"}'
    assert polish_result_text(err) == err


def test_no_hit_gets_caveat_and_is_idempotent():
    empty = "## Search Results (0 found)\n"
    once = append_no_hit_caveat(empty)
    assert "零命中 ≠ 不存在" in once
    assert append_no_hit_caveat(once) == once  # 幂等
    assert "SFC 方法" in once  # 覆盖 Vue 组件盲区


def test_no_results_marker_also_gets_caveat():
    assert "零命中 ≠ 不存在" in append_no_hit_caveat("No results")


def test_populated_result_gets_no_caveat():
    out = append_no_hit_caveat("## Search Results (8 found)\n\n### x (function)\ny:1\n")
    assert "零命中 ≠ 不存在" not in out


def test_polish_then_caveat_compose():
    empty = "## Search Results (0 found)\n"
    out = append_no_hit_caveat(polish_result_text(empty))
    assert out.startswith("## Search Results (0 found)")
    assert "零命中 ≠ 不存在" in out
