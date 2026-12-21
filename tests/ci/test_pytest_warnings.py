"""Exercise warning escalation through the checkout's pytest entry point."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit


ROOT = repository_root()
FIXTURES = Path(__file__).with_name("fixtures")


def run_probe(name, *options, **extra_env):
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTHONWARNINGS", None)
    env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-B", "-m", "pytest", *options, str(FIXTURES / name)],
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_first_party_deprecation_fails_pytest():
    result = run_probe("warnings_probe.py", "-q")
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout
    assert "DeprecationWarning: First-party warning policy probe" in (
        result.stdout
    )


def test_property_tests_pass_without_a_usable_example_database(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    # Verbose output prints the changed settings, which reads the default
    # database location even when the active profile disables it.
    result = run_probe(
        "hypothesis_probe.py",
        "-v",
        HYPOTHESIS_STORAGE_DIRECTORY=str(blocker / "store"),
    )
    assert result.returncode == pytest.ExitCode.OK, result.stdout


def test_unknown_pytest_config_key_fails(tmp_path):
    config = tmp_path / "pyproject.toml"
    config.write_text(
        (ROOT / "pyproject.toml")
        .read_text()
        .replace(
            "[tool.pytest.ini_options]",
            "[tool.pytest.ini_options]\nproof_unknown_option = true",
        )
    )
    result = run_probe(
        "xfail_probe.py", "-c", str(config), "--rootdir", str(ROOT)
    )
    assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout
    assert "Unknown config option: proof_unknown_option" in result.stderr


def test_unexpected_pass_fails_under_repository_config():
    result = run_probe("xfail_probe.py")
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout
    assert "XPASS(strict)" in result.stdout
