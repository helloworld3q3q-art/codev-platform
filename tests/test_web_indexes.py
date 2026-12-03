from __future__ import annotations

from types import SimpleNamespace

from codev_platform.core import config
from codev_platform.web.routes import indexes


def test_index_status_exposes_manifest_repo_commit_vector(monkeypatch):
    main_commit = "a" * 40
    source_commit = "b" * 40
    monkeypatch.setattr(
        config,
        "load_config",
        lambda: {"projects": {"demo-workspace": {"repo_path": "/repo"}}},
    )
    monkeypatch.setattr(
        "codev_platform.index_manifest.freshness",
        lambda _project_id, _repo: [{
            "kind": "codegraph",
            "status": "ok",
            "git_commit": main_commit,
            "repo_commits": {"main": main_commit, "demo-web": source_commit},
            "fresh": True,
            "reason": "对齐 HEAD",
            "finished_at": 2.0,
            "elapsed_sec": 1.0,
            "head": main_commit,
        }],
    )
    request = SimpleNamespace(state=SimpleNamespace(request_id="request-1"))

    result = indexes.index_status(request, (None, "demo-workspace"))

    assert result.data is not None
    assert result.data.items[0].repoCommits == {
        "main": main_commit,
        "demo-web": source_commit,
    }
