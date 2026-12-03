"""按仓独立输入：单仓脏 / 瞬时失败仅跳过该仓（诚实记账、可续），不连坐其余仓。

reindex-per-repo-independent-build 任务配套测试。
"""
from pathlib import Path

import pytest

from codev_platform.reindex import attempt_inputs as ai
from codev_platform.reindex import git_sync

_HEAD = "a" * 40
_TREE = "b" * 40


def _repo(key: str) -> ai._ResolvedRepo:
    return ai._ResolvedRepo(key=key, root=Path(f"/repos/{key}"))


def _patch(monkeypatch, states: dict[str, str]) -> None:
    """states: repo key -> ok | dirty | transient | badid"""

    def _state(root: object) -> str:
        return states.get(Path(root).name, "ok")

    def _clean(root, **_k):
        s = _state(root)
        if s == "transient":
            raise git_sync.CleanCheckTransientError("io")
        return s != "dirty"

    def _head(root, **_k):
        return None if _state(root) == "badid" else _HEAD

    def _tree(root, **_k):
        return None if _state(root) == "badid" else _TREE

    monkeypatch.setattr(ai.git_sync, "repo_is_clean", _clean)
    monkeypatch.setattr(ai.git_sync, "repo_head", _head)
    monkeypatch.setattr(ai.git_sync, "repo_tree", _tree)


def test_single_dirty_repo_skipped_others_proceed(monkeypatch):
    _patch(monkeypatch, {"demo-web": "dirty"})
    repos = (_repo("main"), _repo("demo-web"), _repo("demo-svc-orders"))
    mi = ai._snapshot(repos)
    assert [k for k, _ in mi.input_commits] == ["main", "demo-svc-orders"]
    assert [k for k, _ in mi.input_trees] == ["main", "demo-svc-orders"]
    assert dict(mi.skipped)["demo-web"] == "configured 仓库工作树不干净: demo-web"


def test_transient_skip_records_retryable_note(monkeypatch):
    _patch(monkeypatch, {"demo-web": "transient"})
    mi = ai._snapshot((_repo("main"), _repo("demo-web")))
    assert "瞬时" in dict(mi.skipped)["demo-web"]
    assert [k for k, _ in mi.input_commits] == ["main"]


def test_bad_identity_skipped(monkeypatch):
    _patch(monkeypatch, {"x": "badid"})
    mi = ai._snapshot((_repo("main"), _repo("x")))
    assert dict(mi.skipped)["x"] == "configured 仓库 Git 身份不可验证: x"


def test_all_unusable_raises_retryable(monkeypatch):
    _patch(monkeypatch, {"main": "dirty", "x": "transient"})
    with pytest.raises(ai.AttemptInputError) as ei:
        ai._snapshot((_repo("main"), _repo("x")))
    assert ei.value.retryable is True
    assert ei.value.outcome is ai.AttemptOutcome.RETRYABLE


def test_all_clean_no_skipped(monkeypatch):
    _patch(monkeypatch, {})
    mi = ai._snapshot((_repo("main"), _repo("x")))
    assert mi.skipped == ()
    assert len(mi.input_commits) == 2


def test_snapshot_equality_includes_skipped(monkeypatch):
    # verify() 的漂移判定 compares snapshots；skipped 必须参与等值且确定
    _patch(monkeypatch, {"x": "dirty"})
    a = ai._snapshot((_repo("main"), _repo("x")))
    b = ai._snapshot((_repo("main"), _repo("x")))
    assert a == b


def test_main_skipped_fails_retryable_anchor_rule(monkeypatch):
    # 不变量②: 主仓(anchor)不洁时整体可重试跳过, 防 lane 经根锚读到未提交内容
    _patch(monkeypatch, {"main": "dirty"})
    with pytest.raises(ai.AttemptInputError) as ei:
        ai._snapshot((_repo("main"), _repo("x")))
    assert ei.value.retryable is True


def test_refreeze_vector_excludes_skipped_repos(monkeypatch):
    # 不变量②: 被跳过仓退出冻结向量, lane(project_repo_specs)不得读其工作树
    from types import SimpleNamespace

    calls: list[list[object]] = []
    monkeypatch.setattr(
        ai.repo_catalog,
        "install_runtime_repo_override",
        lambda _cfg, _pid, specs: calls.append(list(specs)),
    )
    specs = (
        SimpleNamespace(is_main=True, tag="", root=Path("/repos/main")),
        SimpleNamespace(is_main=False, tag="demo-web", root=Path("/repos/demo-web")),
        SimpleNamespace(is_main=False, tag="demo-svc-orders", root=Path("/repos/demo-orders")),
    )
    mi = ai.MaterializedInput(
        "/repos/main",
        (("main", _HEAD), ("demo-svc-orders", _HEAD)),
        (("main", _TREE), ("demo-svc-orders", _TREE)),
        (("demo-web", "configured 仓库工作树不干净: demo-web"),),
    )
    ai._refreeze_input_vector({}, "demo-workspace", specs, mi)
    frozen = calls[-1]
    assert len(frozen) == 2
    assert all(getattr(s, "tag", "") != "demo-web" for s in frozen)
