"""Exercise the weekly review's offline command with recorded Issue states."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci import exception_report

pytestmark = pytest.mark.unit
FIXTURES = Path(__file__).with_name("fixtures")
ISSUES = FIXTURES / "weekly_issue.json"


@pytest.fixture
def review_command(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    files = {
        "scripts/ci/exception-registry.toml": (
            FIXTURES / "weekly_registry.toml"
        ).read_text(),
        "dependencies/uv.lock": (FIXTURES / "weekly_lock.toml").read_text(),
        "web/package-lock.json": '{"packages": {}}',
        "scripts/ci/jscpd/package-lock.json": '{"packages": {}}',
    }
    for name, contents in files.items():
        path = checkout / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
    subprocess.run(
        ["git", "init", "--quiet"], cwd=checkout, check=True, timeout=10
    )
    subprocess.run(
        ["git", "add", "--", *files], cwd=checkout, check=True, timeout=10
    )
    return [
        sys.executable,
        "-B",
        "-m",
        "scripts.ci.exception_report",
        "--fixture-root",
        str(checkout),
        "--date",
        "2026-12-17",
        "--fixture",
    ]


def run_fixture(command, issues):
    return subprocess.run(
        [*command, str(issues)],
        cwd=exception_report.ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_weekly_dry_run_reports_due_and_closed_issues(review_command):
    result = run_fixture(review_command, ISSUES)
    assert result.returncode == 0, result.stderr
    due, _, closed = result.stdout.partition("## Closed tracking Issues")
    assert "## Expired or due within 14 days" in due
    assert "2026-12-31 · `python-version-forks` due (1.0, 2.0) (#11)" in due
    assert "closed (1.0, 2.0)" not in due
    assert "1 tracked entries in closed #10" in closed
    assert "  - closed (1.0, 2.0)" in closed
    assert "due (1.0, 2.0)" not in closed


def test_weekly_dry_run_requires_recorded_tracking_issues(
    review_command, tmp_path
):
    fixture = json.loads(ISSUES.read_text())
    del fixture["tracking"]["10"]
    incomplete = tmp_path / "incomplete-issues.json"
    incomplete.write_text(json.dumps(fixture))
    result = run_fixture(review_command, incomplete)
    assert result.returncode == 1
    assert not result.stdout
    assert result.stderr == "Add recorded tracking Issues to --fixture: #10\n"
