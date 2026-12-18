"""Shared CI tool installer behaviour."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
COMMON = ROOT / "scripts/ci/install-common.sh"
FIXTURE = Path(__file__).with_name("fixtures") / "install-scratch-mode.sh"


def test_installed_tool_root_stays_readable_for_other_users(tmp_path):
    # The CI image installs tools as root and runs checks as the caller's UID.
    result = subprocess.run(
        ["bash", str(FIXTURE), str(COMMON), str(tmp_path / "tool")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "755"
