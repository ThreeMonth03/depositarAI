"""Shared CI tool installer behaviour."""

import hashlib
import os
import subprocess
from pathlib import Path

import pytest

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


@pytest.mark.parametrize("tool", ["gitleaks", "luacheck", "uv"])
@pytest.mark.parametrize("machine", ["x86_64", "aarch64"])
def test_a_damaged_or_foreign_tool_is_not_installed(tmp_path, tool, machine):
    curl = 'touch "$0-called"\nwhile [ "$1" != --output ]; do shift; done\n'
    for name, body in (
        ("curl", curl + 'echo damaged > "$2"'),
        ("uname", f"echo Linux {machine}"),
    ):
        (tmp_path / name).write_text(f"#!/bin/sh\n{body}\n")
        (tmp_path / name).chmod(0o755)
    target = tmp_path / "tools"
    result = subprocess.run(
        ["bash", ROOT / "scripts/ci/install/install-tool.sh", tool, target],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    downloaded = machine == "x86_64"
    assert (tmp_path / "curl-called").exists() == downloaded
    reason = "SHA256" if downloaded else f"This is Linux {machine}."
    assert reason in result.stderr
    assert not target.exists() or not list(target.iterdir())


def test_the_packages_need_a_name(tmp_path):
    result = subprocess.run(
        ["bash", "scripts/ci/install/packages.sh", tmp_path / "packages"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "DIRECTORY NAME..." in result.stderr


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


@pytest.mark.parametrize(
    ("environment", "seconds"),
    [({}, "120"), ({"DOWNLOAD_MAX_SECONDS": "7200"}, "7200")],
)
@pytest.mark.parametrize("content", ["model", "damaged", "broken"])
def test_only_a_complete_download_replaces_a_file(
    tmp_path, environment, seconds, content
):
    stub = tmp_path / "curl"
    stub.write_text(
        '#!/bin/bash\nprintf "%s\\n" "$@" > arguments\n'
        "while [[ $1 != --output ]]; do shift; done\n"
        f'printf {content} > "$2"\n[[ {content} != broken ]]\n'
    )
    stub.chmod(0o755)
    environ = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    environ.pop("DOWNLOAD_MAX_SECONDS", None)
    digest = hashlib.sha256(b"model").hexdigest()
    (tmp_path / "file").write_text("earlier")
    result = subprocess.run(
        ["bash", str(COMMON), "https://example.test/file", digest, "file"],
        cwd=tmp_path,
        env=environ | environment,
        capture_output=True,
        check=False,
    )
    complete = content == "model"
    assert (result.returncode == 0) == complete
    assert (tmp_path / "file").read_text() == (
        "model" if complete else "earlier"
    )
    assert {path.name for path in tmp_path.iterdir()} == {
        "arguments",
        "curl",
        "file",
    }
    arguments = (tmp_path / "arguments").read_text().splitlines()
    assert arguments[arguments.index("--max-time") + 1] == seconds
