"""Exercise workflow completion events and rolling Issue updates offline."""

from pathlib import Path

import pytest
import yaml

from scripts.ci import main_alert, main_workflows

pytestmark = pytest.mark.unit
WORKFLOWS = Path(__file__).resolve().parents[3] / ".github/workflows"
NAME = "Container image security"
TITLE = f"Main is failing · {NAME}"
URL = "https://example.test/actions/runs/10"
SHA = "b" * 40


def test_workflow_names_match_files_and_trigger():
    listed = main_workflows.workflows()
    for filename, name in listed.items():
        assert (
            yaml.safe_load((WORKFLOWS / filename).read_text())["name"] == name
        )
    alert = yaml.safe_load((WORKFLOWS / "main-alert.yml").read_text())
    trigger = alert.get("on", alert.get(True))["workflow_run"]
    assert sorted(trigger["workflows"]) == sorted(listed.values())


class GitHub:
    def __init__(self):
        self.issue = None
        self.latest = {}
        self.jobs = []
        self.writes = []
        self.reads = []

    def __call__(self, path, *flags, payload=None):
        if payload is not None:
            self.writes.append((path, flags[-1], payload))
            return {}
        self.reads.append(path)
        if path.startswith("actions/workflows/7/"):
            event = path.split("&event=")[-1]
            return {"workflow_runs": self.latest.get(event, [])}
        if path == "actions/runs/10/attempts/1/jobs?per_page=100":
            assert flags == ("--paginate", "--slurp")
            return [{"jobs": self.jobs}]
        assert path.startswith("issues?state=all&creator=")
        return [[self.issue] if self.issue else []]


@pytest.fixture
def github():
    return GitHub()


@pytest.fixture
def completion():
    return {
        "action": "completed",
        "workflow": {"name": NAME},
        "workflow_run": {
            "id": 10,
            "workflow_id": 7,
            "run_attempt": 1,
            "created_at": "2026-12-19T15:00:00Z",
            "head_branch": "main",
            "event": "schedule",
            "conclusion": "failure",
            "head_sha": SHA,
            "html_url": URL,
        },
    }


def test_failed_schedule_opens_issue(github, completion):
    github.jobs = [
        {
            "name": "Trivy / opensearch-base",
            "conclusion": "failure",
            "steps": [
                {"name": "Later step", "conclusion": "failure", "number": 4},
                {
                    "name": "Scan packages",
                    "conclusion": "failure",
                    "number": 2,
                },
            ],
        },
        {"name": "Passing job", "conclusion": "success"},
    ]
    main_alert.handle(completion, github)
    ((path, method, payload),) = github.writes
    assert (path, method) == ("issues", "POST")
    assert payload["title"] == TITLE
    assert payload["labels"] == ["bug", "area:ci", "priority:P1"]
    body = payload["body"]
    assert all(value in body for value in (NAME, SHA, URL))
    assert "Trivy / opensearch-base** · Scan packages" in body
    assert "Later step" not in body and "Passing job" not in body


@pytest.mark.parametrize("state", ["open", "closed"])
def test_timed_out_push_updates_existing_issue(github, completion, state):
    github.issue = {
        "number": 42,
        "title": TITLE,
        "state": state,
        "body": "Old",
    }
    github.jobs = [{"name": "Scan", "conclusion": "timed_out", "steps": []}]
    completion["workflow_run"].update(conclusion="timed_out", event="push")
    main_alert.handle(completion, github)
    ((path, method, payload),) = github.writes
    assert (path, method) == ("issues/42", "PATCH")
    assert payload["state"] == "open"
    assert "**Scan** · No failing step reported" in payload["body"]


def test_success_closes_issue_and_names_green_run(github, completion):
    github.issue = {"number": 42, "title": TITLE, "state": "open"}
    completion["workflow_run"]["conclusion"] = "success"
    main_alert.handle(completion, github)
    assert github.writes == [
        ("issues/42/comments", "POST", {"body": f"[{NAME} is green]({URL})."}),
        (
            "issues/42",
            "PATCH",
            {"state": "closed", "state_reason": "completed"},
        ),
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"head_branch": "topic"},
        {"event": "pull_request"},
        {"event": "workflow_dispatch"},
        {"conclusion": "cancelled"},
    ],
)
def test_ineligible_completion_has_no_side_effects(github, completion, change):
    completion["workflow_run"].update(change)
    main_alert.handle(completion, github)
    assert not (github.reads or github.writes)


def test_late_failure_follows_newer_success(github, completion):
    github.latest["push"] = [
        completion["workflow_run"]
        | {
            "id": 11,
            "event": "push",
            "conclusion": "success",
        }
    ]
    main_alert.handle(completion, github)
    assert github.writes == []
