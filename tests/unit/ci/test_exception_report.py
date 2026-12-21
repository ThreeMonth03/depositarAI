"""Exercise the weekly review with recorded Issues and fake GitHub calls."""

import json
import subprocess
import sys
from datetime import date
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


def test_publish_finds_rolling_issue_on_second_page(monkeypatch, capsys):
    fixture = json.loads(ISSUES.read_text())
    ((rolling, unrelated),) = fixture["issue_pages"]
    pages = [[unrelated], [rolling]]
    endpoint = "repos/o/r/issues"
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            output = "\n".join(json.dumps(page) for page in pages) + "\n"
            return subprocess.CompletedProcess(args, 0, stdout=output)
        assert json.loads(kwargs["input"])["state"] == "open"
        return subprocess.CompletedProcess(args, 0, stdout='{"number": 77}')

    monkeypatch.setattr(exception_report.subprocess, "run", run)
    exception_report.publish({}, date(2026, 12, 17), "o/r")
    assert calls == [
        [
            "gh",
            "api",
            f"{endpoint}?state=all&creator=github-actions%5Bbot%5D&per_page=100",
            "--paginate",
            "--jq",
            ".",
        ],
        ["gh", "api", "--method", "PATCH", f"{endpoint}/77", "--input", "-"],
    ]
    assert capsys.readouterr().out == "Refreshed exception review Issue #77\n"


@pytest.mark.parametrize(
    "suffix", ["", " " + "x" * 500], ids=["short", "long"]
)
def test_github_failure_reports_bounded_redacted_stderr(monkeypatch, suffix):
    token = "fake-workflow-token"
    stored_token = "ghp_" + "a" * 36
    monkeypatch.setenv("GH_TOKEN", token)

    def run(args, **_kwargs):
        stderr = f"gh: HTTP 403\n{token} {stored_token}{suffix}"
        return subprocess.CompletedProcess(args, 1, stdout="", stderr=stderr)

    monkeypatch.setattr(exception_report.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="gh api exited 1") as error:
        exception_report.github("repos/o/r/issues")
    message = str(error.value)
    assert "gh: HTTP 403 [redacted] [redacted]" in message
    assert token not in message and stored_token not in message
    assert len(message) < 350
    assert message.endswith("...") == bool(suffix)
