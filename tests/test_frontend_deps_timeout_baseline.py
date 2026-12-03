"""frontend_deps 失败基线: 同指纹未变不再重复全量分析(治 30min/轮 depcruise 超时税)。

frontend-deps-timeout-tax 任务配套测试。
"""
import json
import subprocess
from pathlib import Path

from codev_platform.plugins.builtin._stack_scan import frontend_deps as fd


class _Proc:
    def __init__(self, rc: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = rc
        self.stdout = stdout
        self.stderr = stderr


def _fake_env(monkeypatch, tmp_path: Path, runner):
    """runner 为 run_tree 替身(自行计数/抛错)。返回 (front, cache_file)。"""
    front = tmp_path / "front"
    (front / "src").mkdir(parents=True)
    cf = tmp_path / "cache.json"
    monkeypatch.setattr(fd, "_depcruise_base", lambda _f: ["depcruise"])
    monkeypatch.setattr(fd, "_src_fingerprint", lambda _f: "FP1")
    monkeypatch.setattr(fd, "_cache_file", lambda _pid, _f: cf)
    monkeypatch.setattr(fd, "_source_dirs", lambda _f: ["src"])
    monkeypatch.setattr(fd, "_resolve_setup", lambda _f: ("", []))
    monkeypatch.setattr(fd, "_depcruise_cache_dir", lambda _pid, _f: None)
    monkeypatch.setattr(fd, "run_tree", runner)
    return front, cf


def _timeout_runner(calls: list):
    def runner(*_a, **_k):
        calls.append(1)
        raise subprocess.TimeoutExpired(cmd=["depcruise"], timeout=1800)
    return runner


def test_timeout_writes_baseline_then_same_fp_skips(monkeypatch, tmp_path):
    calls: list = []
    front, cf = _fake_env(monkeypatch, tmp_path, _timeout_runner(calls))

    assert fd._run_depcruise(front, "demo-workspace") is None
    assert len(calls) == 1
    saved = json.loads(cf.read_text(encoding="utf-8"))
    assert saved["data"] is None
    assert saved["fingerprint"] == "FP1"
    assert "Timeout" in saved["note"]

    # 同指纹第二轮: 跳过重复全量, 不再 spawn
    assert fd._run_depcruise(front, "demo-workspace") is None
    assert len(calls) == 1


def test_fingerprint_change_reruns_after_baseline(monkeypatch, tmp_path):
    calls: list = []
    front, cf = _fake_env(monkeypatch, tmp_path, _timeout_runner(calls))
    assert fd._run_depcruise(front, "demo-workspace") is None

    monkeypatch.setattr(fd, "_src_fingerprint", lambda _f: "FP2")  # 源码变了
    assert fd._run_depcruise(front, "demo-workspace") is None
    assert len(calls) == 2  # 指纹变 → 重扫 ✓
    assert json.loads(cf.read_text(encoding="utf-8"))["fingerprint"] == "FP2"


def test_rc_nonzero_writes_baseline_and_skips(monkeypatch, tmp_path):
    calls: list = []

    def runner(*_a, **_k):
        calls.append(1)
        return _Proc(2, stderr="boom")

    front, cf = _fake_env(monkeypatch, tmp_path, runner)
    assert fd._run_depcruise(front, "demo-workspace") is None
    saved = json.loads(cf.read_text(encoding="utf-8"))
    assert saved["data"] is None and saved["note"] == "rc=2"

    assert fd._run_depcruise(front, "demo-workspace") is None
    assert len(calls) == 1  # 失败基线同样免重复付费 ✓


def test_success_cache_reused_unchanged(monkeypatch, tmp_path):
    calls: list = []

    def runner(*_a, **_k):
        calls.append(1)
        return _Proc(0, stdout='{"modules": [{"source": "src/a.ts"}]}')

    front, cf = _fake_env(monkeypatch, tmp_path, runner)
    first = fd._run_depcruise(front, "demo-workspace")
    second = fd._run_depcruise(front, "demo-workspace")
    assert first == second == {"modules": [{"source": "src/a.ts"}]}
    assert len(calls) == 1  # 成功缓存复用回归 ✓
