"""WSL 旧全量部署脚本的退役门禁契约。"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest


_ROOT = Path(__file__).resolve().parents[1]
_SERVER_INSTALLER = _ROOT / "scripts" / "install-wsl-runtime.sh"
_WINDOWS_LAUNCHER = _ROOT / "scripts" / "install-wsl-runtime.bat"


def test_服务器脚本固定只跟随upstream_dev且拒绝github() -> None:
    content = _SERVER_INSTALLER.read_text(encoding="utf-8")

    assert 'PRODUCTION_REMOTE="upstream"' in content
    assert 'PRODUCTION_BRANCH="dev"' in content
    assert "refs/remotes/${PRODUCTION_REMOTE}/${PRODUCTION_BRANCH}" in content
    assert "github.com 禁止作为生产远端" in content
    assert "origin" not in content


def test_旧全量部署入口明确退役且不触发任何部署副作用() -> None:
    content = _SERVER_INSTALLER.read_text(encoding="utf-8")

    assert "旧全量部署入口已退役" in content
    assert "runtime promote" in content
    assert "runtime deploy" not in content
    assert "baseline_revision" not in content
    assert "DeploymentPlan" not in content
    assert "pip install" not in content
    assert "systemctl" not in content
    assert "reindex-queue" not in content
    assert "migrate-database" not in content


def test_退役指引固定使用官方日常薄发布参数() -> None:
    content = _SERVER_INSTALLER.read_text(encoding="utf-8")

    assert "--target-revision" in content
    assert "--repo /home/dev/work/codev-platform" in content
    assert "--service-user dev" in content
    assert "--runtime-root /var/lib/codev-platform/runtime" in content
    assert "upstream/dev" in content


def test_windows入口只负责把参数转交给退役服务器入口() -> None:
    content = _WINDOWS_LAUNCHER.read_text(encoding="utf-8-sig")
    lowered = content.lower()

    assert "chcp 65001" in lowered
    assert "install-wsl-runtime.sh" in lowered
    assert "wslpath" in lowered
    assert "wsl.exe" in lowered
    assert "-d ubuntu" in lowered
    assert "%*" in content
    assert "pip install" not in lowered
    assert "systemctl" not in lowered


def test_windows入口保持utf8_bom与crlf避免cmd误解析() -> None:
    content = _WINDOWS_LAUNCHER.read_bytes()

    assert content.startswith(b"\xef\xbb\xbf")
    assert b"\n" not in content.replace(b"\r\n", b"")


def test_linux服务器脚本通过bash语法并输出退役帮助() -> None:
    if os.name == "nt":
        pytest.skip("Windows 的 bash.exe 是 WSL 转发器，不接受 Windows 脚本路径")
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("当前平台没有 bash")

    subprocess.run([bash, "-n", str(_SERVER_INSTALLER)], check=True)
    result = subprocess.run(
        [bash, str(_SERVER_INSTALLER), "--help"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert "旧全量部署入口已退役" in result.stdout
    assert "runtime promote" in result.stdout
    assert "--target-revision" in result.stdout
    assert "--runtime-root" in result.stdout

    rejected = subprocess.run(
        [bash, str(_SERVER_INSTALLER)],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert rejected.returncode == 1
    assert "请改用 runtime promote" in rejected.stderr
