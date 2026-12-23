"""Shared CI tool installer behaviour."""

import os
import subprocess
from pathlib import Path

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
COMMON = ROOT / "scripts/ci/install/install-common.sh"
FIXTURE = Path(__file__).parents[1] / "fixtures" / "install-scratch-mode.sh"


def test_installed_tool_root_stays_readable_for_other_users(tmp_path):
    # The CI image installs tools as root and runs checks as the caller's UID.
    result = subprocess.run(
        ["bash", str(FIXTURE), str(COMMON), str(tmp_path / "tool")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "755"


def test_an_unknown_tool_creates_nothing(tmp_path):
    target = tmp_path / "tools"
    result = subprocess.run(
        [
            "bash",
            ROOT / "scripts/ci/install/install-tool.sh",
            "helmet",
            target,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "Unknown tool: helmet" in result.stderr
    assert not target.exists()


def test_downloader_refuses_extra_arguments(tmp_path, monkeypatch):
    stub = tmp_path / "curl"
    stub.write_text("#!/bin/sh\ntouch curl-called\n")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    url = "https://example.test/archive"
    result = subprocess.run(
        ["bash", str(COMMON), url, "0" * 64, "archive", "--verbose"],
        cwd=tmp_path,
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0
    assert not (tmp_path / "curl-called").exists()
