"""瞬时 I/O 故障与真脏分级：CleanCheckTransientError 不与真脏同判。

reindex-per-repo-independent-build 任务配套测试。
"""
import subprocess
from pathlib import Path

import pytest

from codev_platform.reindex import git_sync


class _Result:
    def __init__(self, rc: int = 0, stdout: str = "") -> None:
        self.returncode = rc
        self.stdout = stdout


def _fake_git(*, dirty: bool = False, untracked: str = "", boom: Exception | None = None):
    def _git(_repo, *args, **_kwargs):
        if boom is not None:
            raise boom
        argv = [a for a in args if isinstance(a, str)]
        if "ls-files" in argv:
            return _Result(0, untracked)
        return _Result(1 if dirty else 0)
    return _git


def test_timeout_raises_transient_not_dirty(monkeypatch):
    monkeypatch.setattr(
        git_sync,
        "_git",
        _fake_git(boom=subprocess.TimeoutExpired(cmd="git", timeout=1)),
    )
    with pytest.raises(git_sync.CleanCheckTransientError):
        git_sync.repo_is_clean(Path("repo"))


def test_oserror_raises_transient(monkeypatch):
    monkeypatch.setattr(git_sync, "_git", _fake_git(boom=OSError("disk 522")))
    with pytest.raises(git_sync.CleanCheckTransientError):
        git_sync.repo_is_clean(Path("repo"))


def test_transient_is_oserror_subclass():
    assert issubclass(git_sync.CleanCheckTransientError, OSError)


def test_real_dirty_still_false(monkeypatch):
    monkeypatch.setattr(git_sync, "_git", _fake_git(dirty=True))
    assert git_sync.repo_is_clean(Path("repo")) is False


def test_untracked_still_false(monkeypatch):
    monkeypatch.setattr(git_sync, "_git", _fake_git(untracked="?? a.txt\n"))
    assert git_sync.repo_is_clean(Path("repo")) is False


def test_clean_returns_true(monkeypatch):
    monkeypatch.setattr(git_sync, "_git", _fake_git())
    assert git_sync.repo_is_clean(Path("repo")) is True
