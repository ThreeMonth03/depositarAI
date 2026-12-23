"""Exercise the weekly review with recorded Issues and fake GitHub calls."""

import json
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from scripts.ci.github import exception_report
from scripts.ci.images import image_python_lock
from scripts.ci.source.exception_lifecycle import collect
from scripts.ci.source.exception_registry import Repository

FIXTURES = Path(__file__).parents[1] / "fixtures"
ISSUES = FIXTURES / "weekly_issue.json"


def test_weekly_review_reports_due_and_closed_issues(tmp_path, monkeypatch):
    files = {
        "scripts/ci/source/exception-registry.toml": (
            FIXTURES / "weekly_registry.toml"
        ).read_text(),
        "dependencies/uv.lock": (FIXTURES / "weekly_lock.toml").read_text(),
        "web/package-lock.json": '{"packages": {}}',
        "scripts/ci/source/jscpd/package-lock.json": '{"packages": {}}',
    }
    for name, contents in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
    for command in (["init", "--quiet"], ["add", "--", *files]):
        subprocess.run(["git", *command], cwd=tmp_path, check=True, timeout=10)
    today = date(2026, 12, 17)
    values, errors = collect(Repository(tmp_path), today, strict=False)
    assert errors == []

    recorded = json.loads(ISSUES.read_text())
    published = []

    def github(*args, payload=None):
        if payload:
            published.append((args, payload["body"]))
            return {"number": 77}
        return recorded["tracking"][args[0].rsplit("/", 1)[1]]

    monkeypatch.setattr(
        exception_report, "github_pages", lambda _: recorded["issue_pages"]
    )
    monkeypatch.setattr(exception_report, "github", github)
    exception_report.publish(values, today, "o/r")
    ((args, body),) = published
    assert args == ("--method", "PATCH", "repos/o/r/issues/77")
    due, _, closed = body.partition("## Closed tracking Issues")
    assert "## Expired or due within 14 days" in due
    assert "2026-12-31 · `python-version-forks` due (1.0, 2.0) (#11)" in due
    assert "closed (1.0, 2.0)" not in due
    assert "1 tracked entries in closed #10" in closed
    assert "  - closed (1.0, 2.0)" in closed
    assert "due (1.0, 2.0)" not in closed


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


@pytest.mark.parametrize("program", [exception_report, image_python_lock])
def test_a_program_refuses_an_argument_that_it_would_ignore(program):
    # The report publishes, also when a former option asks for a preview.
    result = subprocess.run(
        [sys.executable, "-B", "-m", program.__name__, "--fixture", "x"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "unrecognized arguments" in result.stderr
