"""Exercise workflow completion events and rolling Issue updates offline."""

from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from scripts.ci import main_alert, main_workflows
from search.operations.shared.paths import repository_root

pytestmark = pytest.mark.unit
WORKFLOWS = repository_root() / ".github/workflows"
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
        self.attempts = {}
        self.jobs = []
        self.writes = []
        self.reads = []

    def __call__(self, path, *flags, payload=None):
        if payload is not None:
            self.writes.append((path, flags[-1], payload))
            return {}
        self.reads.append(path)
        if path.startswith("actions/workflows/7/"):
            filters = parse_qs(urlsplit(path).query)
            (event,) = filters["event"]
            (status,) = filters.get("status", [None])
            (per_page,) = filters["per_page"]
            return {
                "workflow_runs": [
                    run
                    for run in self.latest.get(event, [])
                    if status in (None, run["status"], run["conclusion"])
                ][: int(per_page)]
            }
        if path == "actions/runs/10/attempts/1/jobs?per_page=100":
            if flags:
                assert flags == ("--paginate", "--slurp")
                return [{"jobs": self.jobs}]
            return {"jobs": self.jobs}
        if "/attempts/" in path:
            return self.attempts[path]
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
            "status": "completed",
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


def test_late_failure_still_reports_after_cancellation(github, completion):
    github.latest["schedule"] = [
        completion["workflow_run"] | {"id": 11, "conclusion": "cancelled"},
        completion["workflow_run"],
    ]
    main_alert.handle(completion, github)
    ((path, method, payload),) = github.writes
    assert (path, method) == ("issues", "POST")
    assert URL in payload["body"]


def test_late_success_reports_failure_from_earlier_attempt(github, completion):
    failure = completion["workflow_run"]
    github.attempts["actions/runs/10/attempts/1"] = failure
    github.latest["schedule"] = [
        failure | {"run_attempt": 2, "conclusion": "cancelled"}
    ]
    completion["workflow_run"] = failure | {
        "id": 9,
        "created_at": "2026-12-19T14:00:00Z",
        "conclusion": "success",
    }
    main_alert.handle(completion, github)
    ((path, method, payload),) = github.writes
    assert (path, method) == ("issues", "POST")
    assert URL in payload["body"]
    assert "actions/runs/10/attempts/1/jobs?per_page=100" in github.reads


def test_light_ci_run_leaves_existing_failure_open(github, completion):
    completion["workflow"]["name"] = "CI"
    completion["workflow_run"].update(event="push", conclusion="success")
    github.jobs = [
        {"name": "main-mode / verify-main-tree", "conclusion": "success"},
        {"name": "validate", "conclusion": "skipped"},
    ]
    main_alert.handle(completion, github)
    assert not github.writes
