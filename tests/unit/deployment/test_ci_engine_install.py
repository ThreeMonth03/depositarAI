"""Exercise the Docker installer modes without a Docker daemon."""

import os
import subprocess

import pytest

from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit
INSTALLER = repository_root() / "scripts/ci/install-test-engine.sh"


@pytest.fixture
def engine_installer(tmp_path):
    commands = tmp_path / "commands"
    commands.mkdir()
    for name, body in {
        "curl": (
            'printf "curl\n" >> "$CALLS"; '
            'while [ "$1" != --output ]; do shift; done; touch "$2"'
        ),
        "sha256sum": "cat >/dev/null",
        "dpkg": 'mkdir -p "$3/usr/bin"; touch "$3/usr/bin/docker"',
        "sudo": 'printf "sudo\n" >> "$CALLS"; exit 99',
    }.items():
        command = commands / name
        command.write_text(f"#!/bin/bash\nset -eu\n{body}\n")
        command.chmod(0o700)

    calls, destination = tmp_path / "calls", tmp_path / "install"

    def install(*args):
        return subprocess.run(
            ["bash", INSTALLER, destination, *args],
            env={
                **os.environ,
                "PATH": f"{commands}:{os.environ['PATH']}",
                "CALLS": str(calls),
                "RUNNER_ENVIRONMENT": "self-hosted",
            },
            capture_output=True,
            text=True,
            timeout=10,
        )

    return install, calls, destination


def test_host_install_requires_a_github_hosted_runner(engine_installer):
    install, calls, destination = engine_installer
    assert install().returncode != 0
    assert not calls.exists()
    assert not destination.exists()


def test_cli_install_uses_only_the_cli_archive(engine_installer):
    install, calls, destination = engine_installer
    result = install("--cli-only")
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"PATH={destination}\n"
    assert calls.read_text().splitlines() == ["curl"]
    assert (destination / "docker").is_file()
