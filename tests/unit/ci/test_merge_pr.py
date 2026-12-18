import fcntl
import json
import subprocess
from itertools import count

import pytest

from scripts.ci import merge_pr

pytestmark = pytest.mark.unit
BASE, HEAD, REBASED = (digit * 40 for digit in "abc")
URL = "https://depositarai.test/jobs/1"


class Commands:
    def __init__(self, directory):
        self.directory = directory
        self.head = HEAD
        self.calls = []
        self.number = self.ready = None
        self.fetched = BASE
        self.behind = self.dependabot = None
        self.reject = False
        self.policy = {
            "strict": True,
            "enabled": True,
            "contexts": ["validate"],
        }
        self.runs = [self.run(1)]
        self.before = []
        self.checks = [[self.check(1)]]

    def run(self, suite, *, number=42, status="completed"):
        return {
            "id": suite,
            "check_suite_id": suite,
            "head_sha": self.head,
            "head_branch": "topic",
            "pull_requests": [{"number": number}],
            "status": status,
            "conclusion": "success",
        }

    def check(self, suite, conclusion="success"):
        return {
            "name": "validate",
            "head_sha": self.head,
            "status": "completed",
            "check_suite": {"id": suite},
            "conclusion": conclusion,
            "html_url": URL,
        }

    def git(self, args):
        if args[0] == "rev-parse":
            revisions = {"HEAD": REBASED, "FETCH_HEAD": self.fetched}
            return revisions.get(args[1], str(self.directory))
        if args[0] == "fetch":
            self.fetched = BASE if args[-1] == "refs/heads/main" else self.head
        if args[0] == "merge-base":
            return HEAD if self.behind == self.number else BASE
        if args[0] == "push":
            self.head = REBASED
            self.runs = [self.run(1)]
            self.checks = [[self.check(1)]]
        return ""

    def api(self, path):
        if path.endswith("/protection"):
            return {
                "required_status_checks": self.policy,
                "enforce_admins": self.policy,
            }
        if "/actions/runs?" in path:
            assert f"head_sha={self.head}" in path
            return [
                {
                    "workflow_runs": self.runs
                    if self.ready == self.number
                    else self.before
                }
            ]
        if "/check-runs?" in path:
            assert f"/commits/{self.head}/" in path
            rows = (
                self.checks.pop(0) if len(self.checks) > 1 else self.checks[0]
            )
            return [{"check_runs": rows}]
        assert path.endswith("/cancel")
        return ""

    def pr(self, action, number, *flags):
        if action == "view":
            self.number = number
            bot = self.dependabot == number
            labels = [
                {"name": name} for name in ("bug", "area:ci", "priority:P2")
            ]
            return {
                "state": "OPEN",
                "baseRefName": "main",
                "isCrossRepository": False,
                "isDraft": self.ready != number,
                "headRefOid": self.head,
                "headRefName": "topic",
                "author": {"login": "app/dependabot" if bot else "worker"},
                "labels": [] if bot else labels,
            }
        if action == "ready":
            self.ready = None if "--undo" in flags else number
        if action == "merge" and self.reject:
            self.runs.append(self.run(2, status="queued"))
            raise subprocess.CalledProcessError(
                1, "gh", stderr="head SHA changed"
            )
        return ""

    def __call__(self, args, **_kwargs):
        self.calls.append(args)
        if args[0] == "git":
            data = self.git(args[3:])
        elif args[1] == "api":
            data = self.api(args[2])
        else:
            assert args[:2] == ("gh", "pr")
            data = self.pr(args[2], int(args[3]), *args[6:])
        stdout = data if isinstance(data, str) else json.dumps(data)
        return subprocess.CompletedProcess(args, 0, stdout, "")


@pytest.fixture
def fake(tmp_path, monkeypatch):
    commands = Commands(tmp_path)
    monkeypatch.setattr(subprocess, "run", commands)
    monkeypatch.setattr(merge_pr.time, "sleep", lambda _delay: None)
    monkeypatch.setattr(merge_pr.time, "monotonic", count(0, 1000).__next__)
    return commands


@pytest.mark.parametrize("field", ["strict", "enabled", "contexts"])
def test_weak_protection(fake, field):
    fake.policy[field] = None
    assert merge_pr.main(["42"]) == 1
    assert not any(call[:2] == ("gh", "pr") for call in fake.calls)


def test_rebase_before_ready(fake):
    fake.behind = 42
    assert merge_pr.main(["42"]) == 0
    (push,) = [call for call in fake.calls if call[3:4] == ("push",)]
    assert f"--force-with-lease=refs/heads/topic:{HEAD}" in push
    assert push[-1] == f"{REBASED}:refs/heads/topic"
    actions = [call[3] if call[0] == "git" else call[2] for call in fake.calls]
    assert (
        actions.index("rebase")
        < actions.index("push")
        < actions.index("ready")
    )
    assert fake.calls[-1][-3:] == ("--squash", "--match-head-commit", REBASED)


@pytest.mark.parametrize("conclusion", ["failure", "cancelled"])
def test_first_failure(fake, capsys, conclusion):
    fake.runs += [
        fake.run(2, status="in_progress"),
        fake.run(3, number=43),
    ]
    fake.checks = [[fake.check(1, conclusion)], [fake.check(3)]]
    assert merge_pr.main(["42", "43"]) == 1
    assert f"validate ({conclusion}) {URL}" in capsys.readouterr().err
    (cancel,) = [call for call in fake.calls if "POST" in call]
    assert cancel[2].endswith("/actions/runs/2/cancel")
    undo = ("gh", "pr", "ready", "42", "-R", merge_pr.REPO, "--undo")
    assert fake.calls.index(cancel) < fake.calls.index(undo)
    assert fake.calls[-1][:4] == ("gh", "pr", "merge", "43")


def test_skipped_draft_does_not_pass_ready_head(fake):
    fake.before = [fake.run(2)]
    fake.runs += [fake.run(2), fake.run(3)]
    skipped = [fake.check(2, "skipped"), fake.check(3, "skipped")]
    wrong_head = fake.check(1) | {"head_sha": BASE}
    fake.checks = [[*skipped, wrong_head], [*skipped, fake.check(1)]]
    assert merge_pr.main(["42"]) == 0
    assert len(fake.checks) == 1


def test_match_head_rejection_is_final(fake, capsys):
    fake.reject = True
    assert merge_pr.main(["42"]) == 1
    (merge,) = [
        call for call in fake.calls if call[:3] == ("gh", "pr", "merge")
    ]
    assert merge[-3:] == ("--squash", "--match-head-commit", HEAD)
    assert fake.calls[-2][2].endswith("/actions/runs/2/cancel")
    assert fake.calls[-1][-1] == "--undo"
    assert "head SHA changed" in capsys.readouterr().err


@pytest.mark.parametrize("outcome", ["merge", "failure", "comment"])
def test_dependabot(fake, capsys, outcome):
    fake.ready = fake.dependabot = 42
    fake.behind = 42 if outcome == "comment" else None
    fake.runs.append(fake.run(3, number=43))
    conclusion = "failure" if outcome == "failure" else "success"
    fake.checks = [[fake.check(1, conclusion), fake.check(3)]]
    assert merge_pr.main(["42", "43"]) == (outcome != "merge")
    assert not any(call[3:4] == ("push",) for call in fake.calls)
    calls = [call for call in fake.calls if call[3:5] == ("42", "-R")]
    expected = [] if outcome == "failure" else [outcome]
    assert [call[2] for call in calls[1:]] == expected
    if outcome == "comment":
        assert calls[-1][-2:] == ("--body", "@dependabot rebase")
        assert "waiting for Dependabot to rebase" in capsys.readouterr().err
    assert fake.calls[-1][:4] == ("gh", "pr", "merge", "43")


def test_lock_refuses_second_invocation(fake):
    with (fake.directory / "merge-pr.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert merge_pr.main(["42"]) == 1
    assert not any(call[0] == "gh" for call in fake.calls)
