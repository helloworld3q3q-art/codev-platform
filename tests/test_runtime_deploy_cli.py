"""生产部署计划加载与退役 CLI 门禁测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from codev_platform.ops.runtime_deploy import (
    cmd_runtime_deploy,
    load_deployment_plan,
)
from codev_platform.runtime_deployment_contract import (
    DeploymentPlan,
    RuntimeDeploymentError,
    decode_legacy_deployment_plan_audit,
)
from tests.runtime_legacy_deployment_fixtures import legacy_plan_audit


def _mapping() -> dict[str, object]:
    return {
        "schema_version": 2,
        "target_revision": "a" * 40,
        "source_repo": "/home/dev/work/codev-platform",
        "runtime_root": "/var/lib/codev-platform/runtime",
        "requirements_lock": "/srv/codev-artifacts/wsl-runtime.lock",
        "approved_requirements": "/srv/codev-artifacts/wsl-runtime.freeze",
        "wheelhouse": "/srv/codev-artifacts/wheelhouse",
        "candidate_root": "/var/tmp/codev-platform-candidates/dev",
        "config_source": "/home/dev/.codev-platform/config.json",
        "environment_source": "/etc/codev-platform/platform.source.env",
        "service_user": "dev",
        "project_id": "codev-platform",
        "require_cuda": True,
        "legacy_takeover_policy_sha256": None,
    }


def _legacy_mapping() -> dict[str, object]:
    return legacy_plan_audit().to_mapping()


def _write_plan(path: Path, mapping: dict[str, object] | None = None) -> None:
    path.write_text(
        json.dumps(_mapping() if mapping is None else mapping, ensure_ascii=False),
        encoding="utf-8",
    )


def test_严格加载固定字段部署计划(tmp_path: Path) -> None:
    path = tmp_path / "deployment-plan.json"
    _write_plan(path)

    plan = load_deployment_plan(path)

    assert plan.to_mapping() == _mapping()


def test_v1只经审计解码且生产加载器拒绝(tmp_path: Path) -> None:
    encoded = json.dumps(_legacy_mapping()).encode("utf-8")
    assert decode_legacy_deployment_plan_audit(encoded).schema_version == 1
    path = tmp_path / "legacy-plan.json"
    path.write_bytes(encoded)

    with pytest.raises(RuntimeDeploymentError, match="部署计划"):
        load_deployment_plan(path)


def test_部署计划拒绝root作为服务账号() -> None:
    mapping = {**_mapping(), "service_user": "root"}

    with pytest.raises(RuntimeDeploymentError, match="非特权"):
        DeploymentPlan(**mapping)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "content",
    (
        '{"schema_version":2,"schema_version":2}',
        json.dumps({**_mapping(), "unknown": "value"}),
        "[]",
        "{not-json}",
    ),
)
def test_重复字段额外字段或畸形JSON全部拒绝(tmp_path: Path, content: str) -> None:
    path = tmp_path / "deployment-plan.json"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(RuntimeDeploymentError, match="部署计划"):
        load_deployment_plan(path)


def test_相对路径和超大计划在解码前拒绝(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "deployment-plan.json"
    path.write_bytes(b" " * (64 * 1024 + 1))

    with pytest.raises(RuntimeDeploymentError):
        load_deployment_plan(path)

    monkeypatch.chdir(tmp_path)
    with pytest.raises(RuntimeDeploymentError):
        load_deployment_plan(Path("deployment-plan.json"))


def test_cli稳定拒绝退役全量部署入口(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "deployment-plan.json"
    _write_plan(path)

    code = cmd_runtime_deploy(type("Args", (), {"plan": path})())

    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert json.loads(captured.err) == {
        "error": "runtime_deploy_retired",
        "kind": "deployment",
        "replacement": "runtime promote",
        "status": "error",
    }
    assert str(path) not in captured.err
