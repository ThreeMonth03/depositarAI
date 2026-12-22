import fcntl
import json
import os
import stat
import subprocess
from hashlib import sha256
from itertools import count
from pathlib import Path
from tempfile import mkdtemp
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
import tomllib

from scripts.ci import (
    ci_image_dev,
    ci_invocation,
    ci_job,
    ci_parity,
    merge_pr,
    verify_main_tree,
)

pytestmark = pytest.mark.unit
BASE, HEAD, REBASED, TREE, MERGE, OLD_BASE = (digit * 40 for digit in "abcdef")
PATCH_ID, CHANGED_PATCH_ID = "1" * 40, "2" * 40
BODY = (
    "## Issue\nCloses #42\n\n## Motivation\nDocument the case.\n\n"
    "## Method\nUse fixtures.\n\n## Results\nThe fixture passed.\n"
)
MANIFEST = (
    '[jobs.lint]\nworkflow = "ci"\ncontainer = false\n'
    'environment = "ci-image"\ncommand = "make lint"\n'
    'suites = ["unittest/hosted"]\n'
    'local = { command = "make lint", suites = ["pytest/fixture"] }'
)
LOCAL_JOBS = tomllib.loads(MANIFEST)["jobs"]


class Commands:
    def __init__(self, directory):
        self.directory = directory
        self.calls = []
        self.fetched = BASE
        self.behind = self.conflict = False
        self.messages = ""
        self.policy = {
            "strict": True,
            "enabled": True,
            "contexts": ["validate"],
        }
        self.info = {
            "state": "OPEN",
            "baseRefName": "main",
            "isCrossRepository": False,
            "isDraft": True,
            "headRefOid": HEAD,
            "headRefName": "topic",
            "author": {"login": merge_pr.OWNER},
            "labels": [
                {"name": name} for name in ("bug", "area:ci", "priority:P2")
            ],
            "title": "Test change",
            "body": BODY,
            "closingIssuesReferences": [
                {"url": f"https://github.com/{merge_pr.REPO}/issues/42"}
            ],
        }
        self.checks = [self.check(1, "failure"), self.check(2)]
        self.merge_tree = TREE
        self.patch_ids = {HEAD: PATCH_ID, REBASED: PATCH_ID}
        self.paths = dict.fromkeys((HEAD, REBASED), b"change.py\0")
        self.base_paths = b"src/base.py\0"
        self.pending_rebased_polls = 0
        self.stale_views = 0
        self.after_push = {}
        self.main_runs = []
        self.main_attempts = {}
        self.pr_run_overrides = {}
        self.variable_error = False
        self.variable = {}
        self.comments = []
        self.statuses = []
        self.jobs = {}
        self.main_head = BASE

    def main_workflow_runs(self, path):
        route = urlsplit(path)
        workflow = route.path.split("/")[-2]
        filters = parse_qs(route.query)
        (status,) = filters.get("status", [None])
        (per_page,) = filters["per_page"]
        (head,) = filters.get("head_sha", [None])
        assert filters["branch"] == ["main"]
        return {
            "workflow_runs": [
                run
                for filename, run in reversed(self.main_runs)
                if filename == workflow
                and run["event"] in filters["event"]
                and status in (None, run["status"], run["conclusion"])
                and head in (None, run["head_sha"])
            ][: int(per_page)]
        }

    def main_run(self, workflow, event, conclusion, *, status="completed"):
        run_id = 100 + len(self.main_runs)
        url = f"https://example.test/actions/runs/{run_id}"
        self.main_runs.append(
            (
                workflow,
                self.run(run_id)
                | {
                    "run_attempt": 1,
                    "event": event,
                    "status": status,
                    "conclusion": conclusion,
                    "head_branch": "main",
                    "head_sha": self.main_head,
                    "html_url": url,
                },
            )
        )
        self.jobs[run_id] = [
            {"name": name, "status": status, "conclusion": conclusion}
            for name in merge_pr.RECOVERY_GATES.get(workflow, ())
        ]
        return url

    def run(self, suite):
        return {
            "id": suite,
            "workflow_id": 100,
            "created_at": "2026-01-01",
            "path": ".github/workflows/ci.yml",
            "run_attempt": 1,
            "conclusion": "success",
            "check_suite_id": suite,
            "head_sha": HEAD,
            "head_branch": "topic",
            "head_repository": {"full_name": merge_pr.REPO},
            "pull_requests": [],
            "status": "completed",
        }

    def check(self, suite, conclusion="success"):
        return {
            "id": suite,
            "name": "validate",
            "head_sha": HEAD,
            "app": {"id": 10, "slug": "github-actions"},
            "status": "completed",
            "check_suite": {"id": suite},
            "conclusion": conclusion,
            "html_url": "https://example.test/jobs/1",
        }

    def diff(self, args):
        if "--raw" in args:
            return b":100644 100644 old new M\0change.py\0"
        base, head = args[-2].split("..")
        expected = OLD_BASE if self.behind and head == HEAD else self.main_head
        assert base == expected
        return self.paths[head] if "-z" in args else head.encode()

    def git(self, args, stdin):
        if args[0] == "rev-parse":
            revisions = {"HEAD": REBASED, "FETCH_HEAD": self.fetched}
            for sha, tree in ((HEAD, TREE), (REBASED, MERGE)):
                revisions.update(
                    {sha + "^{commit}": sha, sha + "^{tree}": tree}
                )
            return revisions.get(args[-1], str(self.directory))
        if args[0] == "fetch":
            self.fetched = (
                self.main_head if args[-1] == "refs/heads/main" else HEAD
            )
        if args[0] == "merge-base":
            return OLD_BASE if self.behind else BASE
        if args[0] == "diff" and args[-1] == "--":
            return self.diff(args)
        if args[0] == "patch-id":
            assert args == ("patch-id", "--stable")
            return f"{self.patch_ids[stdin.decode()]} {'0' * 40}\n".encode()
        if args[0] == "push":
            self.info["headRefOid"] = REBASED
            self.info.update(self.after_push)
        if args[0] == "-c" and self.conflict:
            raise subprocess.CalledProcessError(1, "git")
        return {
            "diff": "conflicted.py",
            "show": MANIFEST,
            "log": self.base_paths if "-z" in args else self.messages,
        }.get(args[0], "")

    def api(self, path):
        if "/actions/workflows/" in path:
            return self.main_workflow_runs(path)
        if path.endswith("/protection"):
            return {
                "required_status_checks": self.policy,
                "enforce_admins": self.policy,
            }
        head = self.info["headRefOid"]
        if "/actions/runs?" in path:
            assert f"head_sha={head}" in path
            suites = [1] if self.info["isDraft"] else [1, 2]
            if head == REBASED:
                suites = [3]
            return [
                {
                    "workflow_runs": [
                        self.run(suite)
                        | self.pr_run_overrides.get(suite, {})
                        | {"head_sha": head}
                        for suite in suites
                    ]
                }
            ]
        if "/check-runs?" in path:
            assert f"/commits/{head}/" in path
            if head == REBASED:
                check = self.check(3) | {"head_sha": REBASED}
                if self.pending_rebased_polls:
                    self.pending_rebased_polls -= 1
                    check.update(status="in_progress", conclusion=None)
                return [{"check_runs": [*self.checks, check]}]
            return [{"check_runs": self.checks}]
        assert path.endswith(f"/git/commits/{MERGE}")
        return {"tree": {"sha": self.merge_tree}}

    def pr(self, action, number, *flags):
        if action == "view":
            if flags[-1] == "state,mergeCommit":
                return {"state": "MERGED", "mergeCommit": {"oid": MERGE}}
            if self.stale_views and self.info["headRefOid"] == REBASED:
                self.stale_views -= 1
                return self.info | {"headRefOid": HEAD}
            return (
                self.info
                if number in {42, 43}
                else self.info | {"state": "CLOSED"}
            )
        if action == "ready":
            self.info["isDraft"] = "--undo" in flags
        return ""

    def gh_api(self, args):
        path = args[2]
        if "/statuses/" in path:
            self.statuses.append(args)
            return "{}"
        if path.endswith(f"/issues/{merge_pr.DIVERGENCE_ISSUE}/comments"):
            self.comments.append(args[-1])
            return json.dumps({"id": len(self.comments)})
        if "/actions/variables/" in path:
            return json.dumps(self.variable)
        if "/jobs?" in path:
            run_id = int(path.split("/actions/runs/")[1].split("/")[0])
            page = {"jobs": self.jobs[run_id]}
            return json.dumps([page] if "--slurp" in args else page)
        if path in self.main_attempts:
            return json.dumps(self.main_attempts[path])
        return json.dumps(self.api(path))

    def __call__(self, *args, cwd=None, stdin=None, text=True):
        if cwd is not None:
            assert args[0] == "git"
        self.calls.append(args)
        if args[0] == "git":
            output = self.git(args[3:], stdin)
            assert isinstance(output, str if text else bytes)
            return output
        if args[1] == "api":
            return self.gh_api(args)
        if args[1] == "variable":
            if self.variable_error:
                raise subprocess.CalledProcessError(1, "gh variable set")
            if args[2] == "delete":
                self.variable = {}
            else:
                self.variable = {"value": args[-1], "updated_at": "now"}
            return ""
        return json.dumps(self.pr(args[2], int(args[3]), *args[6:]))


@pytest.fixture
def fake(tmp_path, monkeypatch):
    commands = Commands(tmp_path)
    monkeypatch.setattr(merge_pr, "command", commands)
    monkeypatch.setattr(merge_pr, "TEMP_ROOT", tmp_path)
    monkeypatch.setattr(ci_parity, "TEMP_ROOT", tmp_path)
    monkeypatch.setattr(merge_pr.time, "sleep", lambda _delay: None)
    monkeypatch.setattr(merge_pr.time, "monotonic", count(0, 1000).__next__)
    directory = Path(mkdtemp(prefix="depositarai-ci-", dir=tmp_path))
    report = ci_image_dev.receipt(
        ci_image_dev.ROOT,
        {"commit": HEAD, "tree": TREE, "base": BASE},
        "pull_request",
        "sha256:" + "b" * 64,
    )
    commands.receipt = report | {
        "result": "pass",
        "lanes": {
            "lint": {
                "result": "pass",
                "invocation": {
                    "argv": ci_job.shell_argv("make lint", local=True),
                    "suites": ["pytest/fixture"],
                    "environment_key": report["environment_key"],
                    "inputs": dict.fromkeys(ci_invocation.DISPATCH_INPUTS),
                },
                "test_counts": {
                    "pytest": {"selected": 2, "executed": 1, "skipped": 1}
                },
            },
            "network-probe": {"result": "pass"},
        },
    }
    commands.receipt_dir = directory
    ci_image_dev.write_receipt(directory, commands.receipt)
    commands.hosted = report | {
        "commit": MERGE,  # The pull_request checkout has a different commit.
        "result": "pass",
        "workflow": "ci",
        "lanes": {
            "lint": {
                "result": "pass",
                "invocation": {
                    "argv": ci_job.shell_argv("make lint", local=False),
                    "suites": ["unittest/hosted"],
                    "environment_key": report["environment_key"],
                    "inputs": dict.fromkeys(ci_invocation.DISPATCH_INPUTS),
                },
            }
        },
    }

    def download(run_id: str, path: Path, attempt: int):
        assert run_id in {"2", "3"}
        assert attempt == commands.pr_run_overrides.get(int(run_id), {}).get(
            "run_attempt", 1
        )
        if commands.hosted:
            ci_image_dev.write_receipt(path, commands.hosted)

    monkeypatch.setattr(ci_parity, "download_receipts", download)
    return commands


def result(capsys, code):
    assert merge_pr.main([f"42@{HEAD}"]) == code
    return json.loads(capsys.readouterr().out)


def change_invocation(lane, change):
    if change == "arguments":
        lane["invocation"]["argv"][-1] += " SUITE=wrong"
    elif change == "suites":
        lane["invocation"]["suites"] = []
    elif change == "no-invocation":
        lane.pop("invocation")
    elif change == "dispatch-key":
        lane["invocation"]["environment_key"] = "wrong"
    elif change == "inputs":
        lane["invocation"]["inputs"]["SUITE"] = "wrong"


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("extra", ["extra-check"]),
        ("arguments", ["lint"]),
        ("suites", ["lint"]),
        ("no-invocation", ["lint"]),
        ("dispatch-key", ["lint"]),
        ("inputs", ["lint"]),
        ("unpublished-image", ["Image digest"]),
        ("digest", ["Image digest"]),
        ("environment", ["Environment key"]),
        ("result", ["lint"]),
        ("workflow", ["ci: missing or invalid hosted receipt", "lint"]),
    ],
)
def test_merge_records_divergence_before_squash(
    fake, capsys, change, expected
):
    hosted = fake.hosted
    lane = hosted["lanes"]["lint"]
    if change == "extra":
        hosted["lanes"]["extra-check"] = {"result": "pass"}
    change_invocation(lane, change)
    if change == "unpublished-image":
        fake.receipt.update(
            image_digest=None, image_digest_source="unpublished"
        )
        ci_image_dev.write_receipt(fake.receipt_dir, fake.receipt)
    if change == "digest":
        hosted["image_digest"] = "sha256:" + "e" * 64
    if change == "environment":
        hosted["environment_key"] = "-".join(["e" * 64] * 3)
    if change == "result":
        lane["result"] = "fail"
    if change == "workflow":
        hosted["workflow"] = "contribution"
    fake.pr_run_overrides[2] = {"run_attempt": 3}

    assert result(capsys, 0)["receipt_divergence"] == expected
    (index,) = [
        i
        for i, call in enumerate(fake.calls)
        if call[:3] == ("gh", "variable", "set")
    ]
    write = fake.calls[index]
    assert write[3] == "CI_RECEIPT_DIVERGENCE"
    assert write[-1] == "1"
    (comment,) = fake.comments
    event, record = comment.split("\n\n")
    assert event == "body=CI receipt divergence"
    assert json.loads(record) == {"pr": 42, "head": HEAD, "checks": expected}
    assert "state=failure" in fake.statuses[0]
    assert any(
        call[:3] == ("gh", "pr", "merge") for call in fake.calls[index + 1 :]
    )


def test_merge_records_unexpected_local_check(fake, capsys):
    fake.receipt["lanes"]["extra-local-check"] = {"result": "pass"}
    ci_image_dev.write_receipt(fake.receipt_dir, fake.receipt)
    assert result(capsys, 0)["receipt_divergence"] == ["extra-local-check"]


def test_merge_records_missing_hosted_receipt(fake, capsys):
    fake.hosted = None
    assert result(capsys, 0)["receipt_divergence"] == [
        "ci: missing or invalid hosted receipt",
        "lint",
    ]


def test_merge_refuses_squash_if_divergence_cannot_be_recorded(fake, capsys):
    fake.hosted = None
    fake.variable_error = True
    assert "gh variable set" in result(capsys, 2)["error"]
    assert not any(call[:3] == ("gh", "pr", "merge") for call in fake.calls)


def test_ci_dev_writer_receipt_is_accepted(fake):
    previous = os.umask(0)
    try:
        ci_image_dev.write_receipt(fake.receipt_dir, fake.receipt)
    finally:
        os.umask(previous)

    info = (fake.receipt_dir / "receipt.json").stat()
    assert stat.S_IMODE(fake.receipt_dir.stat().st_mode) == 0o700
    assert info.st_uid == os.getuid()
    assert info.st_nlink == 1
    assert stat.S_IMODE(info.st_mode) == 0o600
    assert merge_pr.find_receipt(TREE, LOCAL_JOBS, BASE) == fake.receipt


def test_receipt_rejects_directory_owned_by_another_uid(fake, monkeypatch):
    other_uid = fake.receipt_dir.stat().st_uid + 1
    monkeypatch.setattr(os, "getuid", lambda: other_uid)
    assert merge_pr.find_receipt(TREE, LOCAL_JOBS, BASE) is None


def test_receipt_rejects_file_owned_by_another_uid(fake, monkeypatch):
    receipt_stat = (fake.receipt_dir / "receipt.json").stat()
    receipt_inode = receipt_stat.st_dev, receipt_stat.st_ino
    fstat = os.fstat

    def other_file_owner(fd):
        info = fstat(fd)
        if (info.st_dev, info.st_ino) != receipt_inode:
            return info
        return Mock(
            st_mode=info.st_mode,
            st_uid=info.st_uid + 1,
            st_nlink=info.st_nlink,
        )

    monkeypatch.setattr(os, "fstat", other_file_owner)
    assert merge_pr.find_receipt(TREE, LOCAL_JOBS, BASE) is None


@pytest.mark.parametrize("entry", ["directory", "file"])
def test_receipt_rejects_group_write_permissions(fake, entry):
    directory = fake.receipt_dir
    path = directory if entry == "directory" else directory / "receipt.json"
    path.chmod(stat.S_IMODE(path.stat().st_mode) | stat.S_IWGRP)
    assert merge_pr.find_receipt(TREE, LOCAL_JOBS, BASE) is None


@pytest.mark.parametrize("entry", ["directory", "file"])
def test_receipt_rejects_symlinks(fake, monkeypatch, entry):
    candidates = list(merge_pr.receipt_paths())
    directory = fake.receipt_dir
    path = directory if entry == "directory" else directory / "receipt.json"
    target = path.rename(path.parent / "real-entry")
    path.symlink_to(target, target_is_directory=entry == "directory")
    monkeypatch.setattr(merge_pr, "receipt_paths", lambda: candidates)
    assert merge_pr.find_receipt(TREE, LOCAL_JOBS, BASE) is None


def test_receipt_rejects_hard_links(fake):
    path = fake.receipt_dir / "receipt.json"
    path.with_name("extra-link").hardlink_to(path)
    assert merge_pr.find_receipt(TREE, LOCAL_JOBS, BASE) is None


@pytest.mark.parametrize("entry", ["missing", "fifo", "malformed"])
def test_receipt_rejects_unreadable_entries(fake, entry):
    path = fake.receipt_dir / "receipt.json"
    path.unlink()
    if entry == "fifo":
        os.mkfifo(path)
    if entry == "malformed":
        path.write_text("{")
    assert merge_pr.find_receipt(TREE, LOCAL_JOBS, BASE) is None


def test_ready_merge_with_unsafe_receipt_omits_parity_proof(fake, capsys):
    fake.info["isDraft"] = False
    fake.receipt_dir.chmod(0o770)
    assert merge_pr.main([f"42@{HEAD}"]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)["receipt_divergence"] == []
    assert output.err.count("\n") == 1
    assert "missing local receipt" in output.err
    assert not fake.comments
    (status,) = fake.statuses
    assert "state=failure" in status
    assert not any(call[:2] == ("gh", "variable") for call in fake.calls)
    (merge,) = [
        call for call in fake.calls if call[:3] == ("gh", "pr", "merge")
    ]
    assert verify_main_tree.PARITY_TRAILER not in merge[-1]


def test_merge_requires_manifest_with_ready_receipts():
    with pytest.raises(ValueError, match="no pull request receipt workflows"):
        merge_pr.receipt_divergence(None, TREE, {}, {})


@pytest.mark.parametrize(
    "ref", ["42", "42@abc", f"42@{'b' * 64}", f"0@{HEAD}"]
)
def test_merge_requires_full_approved_head(fake, capsys, ref):
    with pytest.raises(SystemExit) as exc:
        merge_pr.main([ref])
    assert exc.value.code == 2
    assert "40-hex SHA" in capsys.readouterr().err
    assert not fake.calls


def test_changed_approved_head_stops_before_updates(fake, capsys):
    fake.behind = True
    assert merge_pr.main([f"42@{OLD_BASE}"]) == 2
    outcome = json.loads(capsys.readouterr().out)
    assert "differs from the approved head" in outcome["error"]
    assert not any(call[3:4] == ("fetch",) for call in fake.calls)
    assert not any(
        call[:2] == ("gh", "pr") and call[2] in {"ready", "merge"}
        for call in fake.calls
    )


def test_red_main_stops_before_rebase(fake, capsys):
    image = fake.main_run("container-images.yml", "schedule", "timed_out")
    ci = fake.main_run("ci.yml", "push", "failure")
    assert result(capsys, 5) == {
        "pr": 42,
        "code": 5,
        "error": "main_red",
        "runs": [ci, image],
    }
    assert not any(call[3:4] == ("fetch",) for call in fake.calls)


def test_green_main_merges(fake, capsys):
    fake.main_run("ci.yml", "push", "failure")
    fake.main_run("ci.yml", "push", "success")
    assert result(capsys, 0)["merge_commit"] == MERGE


def test_main_fix_is_exempt(fake, capsys):
    fake.main_run("ci.yml", "push", "failure")
    fake.info["labels"].append({"name": "status:fixes-main"})
    assert result(capsys, 0)["merge_commit"] == MERGE


def test_latest_completed_main_run_across_events(fake, capsys):
    image = "container-images.yml"
    fake.main_run(image, "push", "success")
    failure = fake.main_run(image, "schedule", "failure")
    fake.main_run(image, "push", None, status="in_progress")
    fake.main_run(image, "workflow_dispatch", "success")
    fake.main_run(image, "pull_request", "success")
    assert result(capsys, 5)["runs"] == [failure]
    fake.main_run(image, "push", "success")
    assert result(capsys, 0)["merge_commit"] == MERGE


@pytest.mark.parametrize("conclusion", ["cancelled", "skipped"])
def test_main_requires_a_decisive_workflow_result(fake, capsys, conclusion):
    workflow = "ci.yml"
    failure = fake.main_run(workflow, "push", "failure")
    fake.main_run(workflow, "push", conclusion)
    assert result(capsys, 5)["runs"] == [failure]
    fake.main_run(workflow, "push", "success")
    assert result(capsys, 0)["merge_commit"] == MERGE


@pytest.mark.parametrize(
    ("status", "conclusion"),
    [("in_progress", None), ("completed", "cancelled")],
)
def test_main_uses_latest_decisive_attempt_during_rerun(
    fake, capsys, status, conclusion
):
    workflow = "ci.yml"
    fake.main_run(workflow, "push", "success")
    failure = fake.main_run(workflow, "push", "failure")
    _, run = fake.main_runs[-1]
    attempts = f"repos/{merge_pr.REPO}/actions/runs/{run['id']}/attempts"
    fake.main_attempts[f"{attempts}/1"] = run.copy()
    fake.main_attempts[f"{attempts}/2"] = run | {
        "run_attempt": 2,
        "conclusion": "skipped",
    }
    run.update(run_attempt=3, status=status, conclusion=conclusion)
    assert result(capsys, 5)["runs"] == [failure]
    run.update(status="completed", conclusion="success")
    for job in fake.jobs[run["id"]]:
        job.update(status="completed", conclusion="success")
    assert result(capsys, 0)["merge_commit"] == MERGE


@pytest.mark.parametrize("field", ["strict", "enabled", "contexts"])
def test_weak_protection(fake, capsys, field):
    fake.policy[field] = [] if field == "contexts" else False
    assert result(capsys, 2)["error"].startswith("main")
    assert not any(call[:2] == ("gh", "pr") for call in fake.calls)


@pytest.mark.parametrize(
    ("key", "value", "error"),
    [
        ("state", "CLOSED", "open PR"),
        ("baseRefName", "release", "targeting main"),
        ("headRefName", "main", "cannot update main"),
        ("author", {"login": "contributor"}, "repository owner"),
        ("author", {"login": "app/dependabot"}, "repository owner"),
        ("isCrossRepository", True, "repository owner"),
        ("body", "Closes #42", "PR description"),
        ("title", "Fixes #42", "directives from the title"),
        ("closingIssuesReferences", [], "closing references differ"),
    ],
)
def test_metadata_refused(fake, capsys, key, value, error):
    fake.info[key] = value
    assert error in result(capsys, 2)["error"]
    assert fake.info["isDraft"]


@pytest.mark.parametrize(
    "labels",
    [
        "area:ci priority:P2",
        "bug enhancement area:ci priority:P2",
        "bug priority:P2",
        "bug area:ci",
        "bug area:ci priority:P1 priority:P2",
        "bug area:ci priority:P9",
        "bug area:ci priority:",
        "question area:ci priority:P2",
    ],
)
def test_labels_refused(fake, capsys, labels):
    fake.info["labels"] = [{"name": name} for name in labels.split()]
    assert "label" in result(capsys, 2)["error"]


@pytest.mark.parametrize(
    "kind",
    ["accessibility", "dependencies", "documentation", "refactor", "research"],
)
def test_every_type_label_merges(fake, capsys, kind):
    fake.info["labels"] = [
        {"name": name} for name in (kind, "area:ci", "priority:P3")
    ]
    assert result(capsys, 0)["merge_commit"] == MERGE


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tree", MERGE),
        ("base", HEAD),
        ("result", "fail"),
        ("dirty", True),
        ("event", "push"),
        ("lanes", {}),
    ],
)
def test_receipt_refused(fake, capsys, field, value):
    ci_image_dev.write_receipt(fake.receipt_dir, fake.receipt | {field: value})
    assert "no passing make ci-dev receipt" in result(capsys, 2)["error"]
    assert fake.info["isDraft"]


@pytest.mark.parametrize(
    "proof",
    [
        {},
        {"test_counts": None},
        {"test_counts": {}},
        {"test_counts": {"pytest": {"selected": 1, "executed": 1}}},
        {
            "test_counts": {
                "pytest": {"selected": 1, "executed": True, "skipped": 0}
            }
        },
        {
            "test_counts": {
                "pytest": {"selected": 0, "executed": 0, "skipped": 0}
            }
        },
        {
            "test_counts": {
                "pytest": {"selected": 2, "executed": 1, "skipped": 0}
            }
        },
        {
            "test_counts": {
                "unittest": {"selected": 1, "executed": 1, "skipped": 0}
            }
        },
    ],
)
def test_draft_requires_complete_receipt_counts(fake, capsys, proof):
    fake.receipt["lanes"]["lint"] = {"result": "pass", **proof}
    ci_image_dev.write_receipt(fake.receipt_dir, fake.receipt)
    assert "no passing make ci-dev receipt" in result(capsys, 2)["error"]
    assert fake.info["isDraft"]


def test_stray_commit_directive(fake, capsys):
    fake.messages = "Fixes #43"
    assert "undeclared issue" in result(capsys, 2)["error"]


def test_commit_issue_url_requires_a_matching_declaration(fake, capsys):
    fake.messages = f"Closes https://github.com/{merge_pr.REPO}/issues/43"
    assert "undeclared issue" in result(capsys, 2)["error"]
    fake.messages = f"Closes https://github.com/{merge_pr.REPO}/issues/42"
    assert result(capsys, 0)["merge_commit"] == MERGE


def test_title_issue_url_requires_the_issue_section(fake, capsys):
    fake.info["title"] = "Closes https://github.com/example/project/issues/42"
    assert "directives from the title" in result(capsys, 2)["error"]


def test_draft_rebase_requires_receipt_for_new_tree(fake, capsys):
    fake.behind = True
    outcome = result(capsys, 2)
    assert outcome["head"] == REBASED
    assert REBASED in outcome["error"]
    (push,) = [call for call in fake.calls if call[3:4] == ("push",)]
    assert f"--force-with-lease=refs/heads/topic:{HEAD}" in push
    assert push[-1] == f"{REBASED}:refs/heads/topic"
    assert fake.info["isDraft"]
    assert not any(call[:3] == ("gh", "pr", "ready") for call in fake.calls)


@pytest.mark.parametrize("case", ["missing", "carried", "disagrees"])
def test_ready_base_only_rebase_waits_for_exact_head(fake, capsys, case):
    fake.behind = True
    fake.info["isDraft"] = False
    fake.merge_tree = MERGE
    fake.pending_rebased_polls = 1
    if case != "missing":
        fake.receipt["base"] = OLD_BASE
        ci_image_dev.write_receipt(fake.receipt_dir, fake.receipt)
        fake.hosted["tree"] = MERGE
        if case == "disagrees":
            fake.hosted["base"] = OLD_BASE
    assert merge_pr.main([f"42@{HEAD}"]) == 0
    output = capsys.readouterr()
    outcome = json.loads(output.out)
    assert outcome["receipt_basis"] == "base_only_rebase"
    assert outcome["patch_id_before"] == outcome["patch_id_after"] == PATCH_ID
    assert outcome["head"] == REBASED
    assert outcome["receipt_divergence"] == []
    if case == "missing":
        assert output.err.count("missing local receipt") == 1
        assert MERGE in output.err.splitlines()[-1]
    if case == "disagrees":
        assert output.err.count("carried receipt disagrees with ready CI") == 1
    assert not fake.comments
    (status,) = fake.statuses
    state = "success" if case == "carried" else "failure"
    assert f"state={state}" in status
    assert not any(call[:2] == ("gh", "variable") for call in fake.calls)
    checks = [
        index
        for index, call in enumerate(fake.calls)
        if f"/commits/{REBASED}/check-runs?" in call[2]
    ]
    (merge_index,) = [
        index
        for index, call in enumerate(fake.calls)
        if call[:3] == ("gh", "pr", "merge")
    ]
    assert len(checks) == 2
    assert checks[-1] < merge_index
    assert fake.calls[merge_index][6:9] == (
        "--squash",
        "--match-head-commit",
        REBASED,
    )
    message = fake.calls[merge_index][-1]
    if case == "carried":
        proof = message.splitlines()[-1].split(": ", 1)[1]
        assert proof.split()[1:] == [HEAD, TREE, MERGE, OLD_BASE, BASE]
        (description,) = [
            arg.removeprefix("description=")
            for arg in status
            if arg.startswith("description=")
        ]
        assert len(description) <= 140
        digest = sha256(proof.encode("ascii")).hexdigest()
        assert description == f"PR #42 on {BASE}: {digest}"
    else:
        assert verify_main_tree.PARITY_TRAILER not in message
        request = Mock()
        assert (
            verify_main_tree.main_mode(request, MERGE, BASE, message, "false")
            == "full"
        )
        request.assert_not_called()
    assert not any(call[:3] == ("gh", "pr", "ready") for call in fake.calls)


@pytest.fixture
def carried_receipt(fake):
    fake.behind = True
    fake.info["isDraft"] = False
    fake.merge_tree = MERGE
    fake.receipt["base"] = OLD_BASE
    ci_image_dev.write_receipt(fake.receipt_dir, fake.receipt)
    fake.hosted["tree"] = MERGE
    return fake


def test_ready_rebase_refuses_receipt_if_base_changed_ci(
    carried_receipt, capsys
):
    fake = carried_receipt
    fake.base_paths = b".github/workflows/ci.yml\0"
    assert merge_pr.main([f"42@{HEAD}"]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out)["receipt_divergence"] == []
    (refusal,) = [
        line for line in output.err.splitlines() if "no CI receipt" in line
    ]
    assert "top-level dot path" in refusal
    assert ".github/workflows/ci.yml" in refusal
    (status,) = fake.statuses
    assert "state=failure" in status
    assert not fake.comments
    assert not fake.variable


@pytest.mark.parametrize(
    ("field", "label"),
    [
        ("image_digest", "Image digest"),
        ("environment_key", "Environment key"),
        ("lock_digests", "Lock digests"),
    ],
)
def test_carried_receipt_records_environment_divergence(
    carried_receipt, capsys, field, label
):
    fake = carried_receipt
    fake.hosted[field] = {
        "image_digest": "sha256:" + "e" * 64,
        "environment_key": "-".join(["e" * 64] * 3),
        "lock_digests": dict.fromkeys(fake.hosted["lock_digests"], "e" * 64),
    }[field]
    fake.hosted["lanes"]["lint"]["result"] = "fail"

    assert result(capsys, 0)["receipt_divergence"] == [label]
    (comment,) = fake.comments
    assert json.loads(comment.split("\n\n")[1])["checks"] == [label]
    assert fake.variable["value"] == "1"
    (status,) = fake.statuses
    assert "state=failure" in status
    (merge_call,) = [
        call for call in fake.calls if call[:3] == ("gh", "pr", "merge")
    ]
    assert verify_main_tree.PARITY_TRAILER not in merge_call[-1]


@pytest.mark.parametrize("changed", ["patch_id", "paths"])
def test_ready_rebase_refuses_changed_patch_or_paths(fake, capsys, changed):
    fake.behind = True
    fake.info["isDraft"] = False
    if changed == "patch_id":
        fake.patch_ids[REBASED] = CHANGED_PATCH_ID
    else:
        fake.paths[REBASED] = b"other.py\0"
    outcome = result(capsys, 2)
    assert outcome["error"] == "receipt_stale_after_rebase"
    assert outcome["patch_id_before"] == PATCH_ID
    assert outcome["patch_id_after"] == fake.patch_ids[REBASED]
    assert fake.info["headRefOid"] == HEAD
    assert fake.info["isDraft"] is False
    assert not any(call[3:4] == ("push",) for call in fake.calls)
    assert not any(call[:3] == ("gh", "pr", "merge") for call in fake.calls)


def test_conflict_preserves_branch(fake, capsys):
    fake.behind = fake.conflict = True
    assert "rebase conflict" in result(capsys, 3)["error"]
    assert any(call[3:5] == ("worktree", "remove") for call in fake.calls)
    assert fake.info["headRefOid"] == HEAD


@pytest.mark.parametrize(
    "slug", ["github-actions", "github-advanced-security"]
)
def test_required_failure(fake, capsys, slug):
    fake.checks[1]["conclusion"] = "failure"
    fake.checks[1]["app"]["slug"] = slug
    assert "validate: failure" in result(capsys, 1)["error"]
    assert not any(call[:3] == ("gh", "pr", "merge") for call in fake.calls)


def test_missing_required_app(fake, capsys):
    fake.policy["checks"] = [{"context": "validate", "app_id": 99}]
    assert "timed out" in result(capsys, 2)["error"]


def test_wait_checks_prefers_ready_run_to_skipped_draft(fake, monkeypatch):
    ready = fake.run(1) | {"status": "in_progress", "conclusion": None}
    skipped = fake.run(2) | {"conclusion": "skipped"}
    fake.info["isDraft"] = False
    fake.pr_run_overrides = {1: ready, 2: skipped}
    fake.checks = [
        fake.check(1, None) | {"status": "in_progress"},
        fake.check(2, "skipped"),
    ]

    def complete_ready_run(_delay):
        ready.update(status="completed", conclusion="success")
        fake.checks[0].update(status="completed", conclusion="success")

    monkeypatch.setattr(merge_pr.time, "sleep", complete_ready_run)
    merge_pr.wait_checks(42, fake.info, set(), {"validate": None})
    assert ready["conclusion"] == "success"
    assert merge_pr.latest_runs([ready, skipped], set()) == {1: ready}


def test_wait_checks_uses_passing_ready_rerun(fake):
    ready = fake.run(1) | {"run_attempt": 1, "conclusion": "cancelled"}
    skipped = fake.run(2) | {"conclusion": "skipped"}
    fake.info["isDraft"] = False
    fake.pr_run_overrides = {1: ready, 2: skipped}
    fake.checks = [fake.check(1, "cancelled"), fake.check(2, "skipped")]
    with pytest.raises(merge_pr.ChecksFailed, match="validate: cancelled"):
        merge_pr.wait_checks(42, fake.info, set(), {"validate": None})

    ready.update(run_attempt=2, conclusion="success")
    fake.checks.append(fake.check(1) | {"id": 3})
    merge_pr.wait_checks(42, fake.info, set(), {"validate": None})


@pytest.mark.parametrize(
    ("created_at", "run_id"), [("2026-01-02", 1), ("2026-01-01", 3)]
)
def test_latest_runs_chooses_newest_non_skipped(fake, created_at, run_id):
    older = fake.run(2) | {"conclusion": "success"}
    newer = fake.run(run_id) | {
        "created_at": created_at,
        "status": "in_progress",
        "conclusion": None,
    }
    assert merge_pr.latest_runs([newer, older], set()) == {run_id: newer}


def test_wait_checks_keeps_waiting_with_only_new_skipped_runs(fake):
    ready = fake.run(1) | {"conclusion": "success"}
    skipped = fake.run(2) | {"conclusion": "skipped"}
    fake.info["isDraft"] = False
    fake.pr_run_overrides = {1: ready, 2: skipped}
    fake.checks = [fake.check(1), fake.check(2, "skipped")]
    assert merge_pr.latest_runs([ready, skipped], {1}) == {2: skipped}
    with pytest.raises(ValueError, match="timed out waiting"):
        merge_pr.wait_checks(42, fake.info, {1}, {"validate": None})


def test_tree_mismatch_after_merge(fake, capsys):
    fake.merge_tree = BASE
    assert MERGE in result(capsys, 2)["error"]


def test_queue_continues_and_merges_exact_head(fake, capsys):
    assert merge_pr.main([f"41@{HEAD}", f"42@{HEAD.upper()}"]) == 2
    first, second = map(json.loads, capsys.readouterr().out.splitlines())
    assert first["code"] == 2
    assert second == {
        "pr": 42,
        "code": 0,
        "head": HEAD,
        "merge_commit": MERGE,
        "patch_id_after": PATCH_ID,
        "patch_id_before": PATCH_ID,
        "receipt_basis": "head",
        "receipt_divergence": [],
        "tree": TREE,
    }
    assert all(call[:2] != ("gh", "variable") for call in fake.calls)
    (merge,) = [
        call for call in fake.calls if call[:3] == ("gh", "pr", "merge")
    ]
    assert merge[6:9] == ("--squash", "--match-head-commit", HEAD)
    proof = merge[-1].splitlines()[-1].split(": ")[1]
    (status,) = fake.statuses
    assert fake.calls.index(status) < fake.calls.index(merge)
    assert "state=success" in status
    description = verify_main_tree.parity_description(42, BASE, proof)
    assert status[-1] == f"description={description}"


def test_lock_refuses_second_invocation(fake):
    with (fake.directory / "merge-pr.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert merge_pr.main([f"42@{HEAD}"]) == 2
    assert not any(call[0] == "gh" for call in fake.calls)


def test_rebase_waits_until_github_reports_the_pushed_head(fake, capsys):
    fake.behind = True
    fake.info["isDraft"] = False
    fake.merge_tree = MERGE
    fake.stale_views = 3
    outcome = result(capsys, 0)
    assert outcome["head"] == REBASED
    assert outcome["receipt_basis"] == "base_only_rebase"
    assert fake.stale_views == 0


def test_rebase_refuses_when_the_pushed_head_never_appears(fake, capsys):
    fake.behind = True
    fake.info["isDraft"] = False
    fake.stale_views = merge_pr.PUSH_VISIBILITY_POLLS + 1
    outcome = result(capsys, 2)
    assert outcome["error"] == "pushed PR head not visible on GitHub; retry"
    assert not any(call[:3] == ("gh", "pr", "merge") for call in fake.calls)


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"title": "Edited during the push"}, "title"),
        (
            {
                "labels": [
                    {"name": "bug"},
                    {"name": "area:ci"},
                    {"name": "priority:P1"},
                ]
            },
            "labels",
        ),
    ],
)
def test_rebase_refuses_other_metadata_changes(fake, capsys, change, field):
    fake.behind = True
    fake.info["isDraft"] = False
    fake.after_push = change
    outcome = result(capsys, 2)
    assert outcome["error"] == f"rebased PR metadata changed ({field}); retry"
    assert not any(call[:3] == ("gh", "pr", "merge") for call in fake.calls)


def test_successful_batch_reads_rebased_receipt_after_hosted_completion(
    fake, capsys, monkeypatch
):
    wait = merge_pr.wait_checks
    original = fake.main_head
    outcomes = []

    def complete(number, info, previous, required):
        output = capsys.readouterr()
        outcomes.extend(map(json.loads, output.out.splitlines()))
        if number == 42:
            assert not output.err
        else:
            assert f"PR #{number} rebased to {REBASED}." in output.err
            assert "in a worktree at that SHA" in output.err
            assert (
                "make ci-dev CI_DEV_EVENT=pull_request "
                f"CI_DEV_BASE={fake.main_head}" in output.err
            )
        runs = wait(number, info, previous, required)
        if number == 42:
            return runs
        assert info["headRefOid"] == REBASED
        assert fake.main_head != original
        assert (
            merge_pr.find_receipt(
                MERGE,
                ci_parity.source(HEAD, read_git=merge_pr.git)[1],
                fake.main_head,
            )
            is None
        )
        fake.receipt.update(tree=MERGE, base=fake.main_head, commit=REBASED)
        fake.hosted.update(tree=MERGE, base=fake.main_head)
        ci_image_dev.write_receipt(fake.receipt_dir, fake.receipt)
        return runs

    squash = merge_pr.squash

    def advance(number, *args, **kwargs):
        outcome = squash(number, *args, **kwargs)
        if number == 42:
            fake.main_head = "8" * 40
            fake.behind = True
            fake.merge_tree = MERGE
        return outcome

    monkeypatch.setattr(merge_pr, "wait_checks", complete)
    monkeypatch.setattr(merge_pr, "squash", advance)
    assert merge_pr.main([f"42@{HEAD}", f"43@{HEAD}"]) == 0
    outcomes.extend(map(json.loads, capsys.readouterr().out.splitlines()))
    first, second = outcomes
    assert first["receipt_divergence"] == second["receipt_divergence"] == []
    assert second["receipt_basis"] == "base_only_rebase"
    assert "state=success" in fake.statuses[-1]


def test_multiple_divergences_keep_all_records(fake, capsys):
    fake.hosted = None
    assert result(capsys, 0)["receipt_divergence"]
    assert merge_pr.main([f"43@{HEAD}"]) == 0
    assert '"pr": 42' in fake.comments[0]
    assert '"pr": 43' in fake.comments[1]
    assert fake.variable["value"] == "2"


def prepare_recovery(fake, event):
    fake.variable = {"value": "123", "updated_at": "before"}
    for workflow in merge_pr.RECOVERY_GATES:
        fake.main_run(workflow, event, "success")
    if event == "push":
        fake.main_run("main-push.yml", event, "success")


@pytest.mark.parametrize("event", ["push", "schedule"])
def test_clear_checks_all_successful_recovery_jobs(fake, event, capsys):
    prepare_recovery(fake, event)
    assert merge_pr.main(["--clear-divergence", BASE]) == 0
    record = json.loads(capsys.readouterr().out)
    assert record["cleared"] == "123"
    assert ("main-push.yml" in record["runs"]) is (event == "push")
    assert '"value": "123"' in fake.comments[0]
    assert "divergence cleared" in fake.comments[1]
    assert not fake.variable


@pytest.mark.parametrize(
    "blocker",
    [
        "stale",
        "old-run",
        "running",
        "failed",
        "wrong-event",
        "light",
        "container-light",
        "tree-proof",
    ],
)
def test_clear_preserves_flag_without_current_full_success(
    fake, blocker, capsys
):
    prepare_recovery(fake, "push")
    if blocker == "stale":
        fake.main_head = OLD_BASE
    elif blocker == "old-run":
        fake.main_runs[0][1]["head_sha"] = OLD_BASE
    elif blocker in {"running", "failed"}:
        fake.main_run(
            "ci.yml",
            "push",
            "failure" if blocker == "failed" else None,
            status="completed" if blocker == "failed" else "in_progress",
        )
    elif blocker == "wrong-event":
        fake.main_run("ci.yml", "schedule", "success")
    elif blocker == "light":
        fake.jobs[100][0]["conclusion"] = "skipped"
    elif blocker == "container-light":
        job = next(job for job in fake.jobs[103] if job["name"] == "inventory")
        job["name"] = "Changed image inventory"
    else:
        fake.main_runs[-1][1]["conclusion"] = "failure"
    assert merge_pr.main(["--clear-divergence", BASE]) == 2
    assert capsys.readouterr().err
    assert fake.variable["value"] == "123"
    assert not fake.comments


@pytest.mark.parametrize("change", ["main", "variable"])
def test_clear_rechecks_version_under_merge_lock(
    fake, monkeypatch, change, capsys
):
    prepare_recovery(fake, "schedule")
    audit = merge_pr.audit_divergence

    def mutate(*args, **kwargs):
        with (
            (fake.directory / "merge-pr.lock").open("a") as lock,
            pytest.raises(BlockingIOError),
        ):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if change == "main":
            fake.main_head = OLD_BASE
        else:
            fake.variable = fake.variable | {"updated_at": "changed"}
        return audit(*args, **kwargs)

    monkeypatch.setattr(merge_pr, "audit_divergence", mutate)
    assert merge_pr.main(["--clear-divergence", BASE]) == 2
    assert "changed during verification" in capsys.readouterr().err
    assert fake.variable


def test_light_main_push_does_not_mask_full_failure(fake, capsys):
    workflow = "ci.yml"
    failure = fake.main_run(workflow, "schedule", "failure")
    fake.main_run(workflow, "push", "success")
    fake.jobs[101] = [
        {"name": "main-mode / verify-main-tree", "conclusion": "success"}
    ]
    assert result(capsys, 5)["runs"] == [failure]


def test_unconfirmed_divergence_write_holds_merge(fake, capsys, monkeypatch):
    fake.hosted = None
    monkeypatch.setattr(
        merge_pr, "divergence_variable", lambda: {"value": "old"}
    )
    assert "could not be confirmed" in result(capsys, 2)["error"]
    assert fake.comments
    assert not fake.statuses
    assert not any(call[:3] == ("gh", "pr", "merge") for call in fake.calls)


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--clear-divergence", "main"],
        [f"42@{HEAD}", "--clear-divergence", BASE],
    ],
)
def test_invalid_clear_arguments_exit_before_remote_access(fake, args):
    with pytest.raises(SystemExit) as error:
        merge_pr.main(args)
    assert error.value.code == 2
    assert fake.calls == []
