"""CodeGraph 后端启动与请求预算的边界测试。"""
from __future__ import annotations

import pytest

from codev_platform.codegraph.request_budget import backend_call_timeout


def test_已就绪后端只使用请求预算() -> None:
    assert (
        backend_call_timeout(
            backend_ready=True,
            request_timeout_sec=30,
            startup_timeout_sec=20,
        )
        == 30
    )


def test_未就绪后端保留独立启动预算() -> None:
    assert (
        backend_call_timeout(
            backend_ready=False,
            request_timeout_sec=30,
            startup_timeout_sec=20,
        )
        == 50
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("request_timeout_sec", 0),
        ("startup_timeout_sec", 0),
        ("request_timeout_sec", float("inf")),
    ],
)
def test_拒绝非有限正预算(field: str, value: float) -> None:
    values = {
        "backend_ready": True,
        "request_timeout_sec": 30,
        "startup_timeout_sec": 20,
    }
    values[field] = value

    with pytest.raises(ValueError, match=field):
        backend_call_timeout(**values)
