"""Check the merge script with a real repository and a false GitHub."""

import json
import subprocess
import sys

import pytest

from scripts.ci.github import merge_pr

APP = 15368
RED = "https://github.com/example/runs/1"


def git(folder, *args):
    return subprocess.run(
        ["git", "-c", "user.name=a", "-c", "user.email=a@example.org", *args],
        cwd=folder,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def commit(folder, path, text):
    (folder / path).write_text(text)
    git(folder, "add", path)
    git(folder, "commit", "-m", f"Change {path}")
    return git(folder, "rev-parse", "HEAD")


class GitHub:
    """Hold what `gh` reports, and run `during_checks` while checks run."""

    def __init__(self, folder):
        self.remote, self.checkout = folder / "remote", folder / "checkout"
        git(folder, "init", "--bare", "-b", "main", str(self.remote))
        git(folder, "clone", str(self.remote), str(self.checkout))
        self.base = commit(self.checkout, "a.txt", "one\n")
        git(self.checkout, "push", "origin", "HEAD:main")
        git(self.checkout, "switch", "-c", "work")
        self.head = commit(self.checkout, "b.txt", "two\n")
        git(self.checkout, "push", "origin", "work")
        pull = ("refs/pull/5/head", "refs/heads/work")
        git(self.remote, "symbolic-ref", *pull)
        git(self.checkout, "switch", "--detach", "main")
        self.main = {}
        self.strict = True
        self.checks = [("validate", APP, "success")]
        self.ready_checks = []
        self.during_checks = lambda: None
        self.merges = []
        self.pull = {
            "state": "OPEN",
            "baseRefName": "main",
            "isDraft": False,
            "isCrossRepository": False,
            "labels": [
                {"name": name} for name in ("bug", "area:ci", "priority:P2")
            ],
            "headRefName": "work",
            "author": {"login": "ThreeMonth03"},
            "title": "A title",
            "body": "## Issue\nCloses #7\n",
            "closingIssuesReferences": [{"number": 7}],
        }

    def label(self, name):
        self.pull["labels"].append({"name": name})

    def push(self, path, text, branch):
        """Add a commit of another person."""
        git(self.checkout, "fetch", "origin")
        git(self.checkout, "switch", "--detach", f"origin/{branch}")
        commit(self.checkout, path, text)
        git(self.checkout, "push", "origin", f"HEAD:{branch}")
        git(self.checkout, "switch", "--detach", "main")

    def tree(self, branch):
        return git(self.remote, "rev-parse", f"{branch}^{{tree}}")

    def answer(self, *command):
        text = " ".join(command)
        if "main-result.sh" in text:
            return self.main.get(command[-1], "success https://example.org")
        if text.startswith("gh pr view"):
            head = git(self.remote, "rev-parse", "work")
            merged = {"oid": "c0"} if self.merges else None
            return self.pull | {"headRefOid": head, "mergeCommit": merged}
        if text.startswith("gh pr ready"):
            self.pull["isDraft"] = False
            self.checks += self.ready_checks
        elif text.startswith("gh pr merge"):
            self.merges.append(command)
            self.pull["state"] = "MERGED"
        elif "/protection" in text:
            return {
                "required_status_checks": {
                    "strict": self.strict,
                    "checks": [{"context": "validate", "app_id": APP}],
                },
                "enforce_admins": {"enabled": True},
            }
        elif "/check-runs" in text:
            assert git(self.remote, "rev-parse", "work") in text
            self.during_checks()
            rows = [
                {
                    "id": number,
                    "name": name,
                    "app": {"id": app},
                    "conclusion": conclusion,
                    "html_url": "https://example.org",
                }
                for number, (name, app, conclusion) in enumerate(self.checks)
            ]
            # GitHub doesn't promise an order.
            return [{"check_runs": rows[::-1]}]
        elif "/git/commits/c0" in text:
            return {"tree": {"sha": self.tree("work")}}
        else:
            raise AssertionError(command)
        return ""


@pytest.fixture
def github(tmp_path, monkeypatch):
    fake = GitHub(tmp_path)
    original = merge_pr.run

    def run(*command, **options):
        if command[0] == "git":
            return original(*command, **options)
        answer = fake.answer(*command)
        return answer if isinstance(answer, str) else json.dumps(answer)

    monkeypatch.setattr(merge_pr, "run", run)
    monkeypatch.setattr(merge_pr, "REMOTE", str(fake.remote))
    monkeypatch.setattr(merge_pr, "RECEIPTS", tmp_path)
    monkeypatch.setattr(merge_pr, "POLL_SECONDS", 0)
    monkeypatch.setattr(merge_pr, "WAIT_SECONDS", 0.2)
    monkeypatch.setattr(merge_pr.time, "sleep", lambda _: None)
    monkeypatch.setenv("GIT_AUTHOR_NAME", "a")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "a@example.org")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "a")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "a@example.org")
    monkeypatch.chdir(fake.checkout)
    return fake


@pytest.fixture
def merge(github, monkeypatch, capsys):
    def merge(*approvals):
        approvals = approvals or (f"5@{github.head}",)
        monkeypatch.setattr(sys, "argv", ["merge_pr.py", *approvals])
        code = merge_pr.main()
        rows = [
            json.loads(row) for row in capsys.readouterr().out.split("\n")[:-1]
        ]
        assert code == next((row["code"] for row in rows if row["code"]), 0)
        return rows

    return merge


def receipt(github, folder, **changes):
    report = {
        "tree": github.tree("work"),
        "base": github.base,
        "result": "pass",
        "event": "pull_request",
        "partial": False,
        **changes,
    }
    (folder / "depositarai-ci-a").mkdir()
    (folder / "depositarai-ci-a/receipt.json").write_text(json.dumps(report))


def test_a_green_pull_request_is_merged_at_its_exact_commit(github, merge):
    (row,) = merge()
    assert row == {
        "pr": 5,
        "code": 0,
        "head": github.head,
        "merge_commit": "c0",
        "tree": github.tree("work"),
    }
    ((*command,),) = github.merges
    options = dict(zip(command[5::2], command[6::2], strict=True))
    assert options == {
        "--match-head-commit": github.head,
        "--subject": "A title (#5)",
        "--body": github.pull["body"],
    }


@pytest.mark.parametrize(
    ("checks", "code"),
    [
        ([], 2),
        ([("validate", APP, None)], 2),
        ([("validate", APP, "skipped")], 2),
        ([("validate", APP + 1, "success")], 2),
        ([("another", APP, "success")], 2),
        ([("validate", APP, "failure")], 1),
        ([("validate", APP, "cancelled")], 1),
        ([("validate", APP, "success"), ("validate", APP, "failure")], 1),
        ([("validate", APP, "success"), ("validate", APP, None)], 2),
        ([("validate", APP, "failure"), ("validate", APP, "success")], 0),
        ([("validate", APP, "success"), ("validate", APP, "skipped")], 0),
        ([("validate", APP, "success"), ("another", APP, "failure")], 0),
    ],
)
def test_the_newest_result_of_a_required_check_decides(
    github, merge, checks, code
):
    github.checks = checks
    assert merge()[0]["code"] == code
    assert bool(github.merges) == (not code)


@pytest.mark.parametrize(
    "change",
    [
        {"state": "CLOSED"},
        {"baseRefName": "other"},
        {"isCrossRepository": True},
        {"author": {"login": "app/dependabot"}},
        {"labels": [{"name": "bug"}, {"name": "area:ci"}]},
        {"labels": [{"name": "bug"}, {"name": "priority:P1"}]},
        {"labels": [{"name": "area:ci"}, {"name": "priority:P1"}]},
        {"closingIssuesReferences": []},
        {"closingIssuesReferences": [{"number": 7}, {"number": 8}]},
        {"body": "## Issue\nRelated to #7\n"},
    ],
)
def test_a_wrong_author_label_or_closure_stops_the_merge(
    github, merge, change
):
    github.pull |= change
    assert merge()[0]["code"] == 2
    assert not github.merges


def test_another_head_than_the_approved_one_stops_the_merge(github, merge):
    github.push("c.txt", "three\n", "work")
    assert "approved" in merge()[0]["error"]
    assert not github.merges


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (lambda fake: fake.push("c.txt", "x\n", "work"), "during the checks"),
        (lambda fake: fake.push("c.txt", "x\n", "main"), "main has changed"),
        (lambda fake: fake.pull.update(title="B"), "during the checks"),
        (lambda fake: fake.main.update({"ci.yml": f"failure {RED}"}), "red"),
    ],
)
def test_a_change_while_the_checks_run_stops_the_merge(
    github, merge, change, error
):
    head = github.head

    def once():
        github.during_checks = lambda: None
        change(github)

    github.during_checks = once
    assert error in merge(f"5@{head}")[0]["error"]
    assert not github.merges


@pytest.mark.parametrize("result", ["failure", "timed_out", "in_progress"])
def test_a_red_main_holds_all_but_its_repair(github, merge, result):
    github.main["container-images.yml"] = f"{result} {RED}"
    (row,) = merge()
    assert (row["code"], row["error"], row["runs"]) == (5, "main_red", [RED])
    github.main["container-images.yml"] = ""
    assert merge()[0]["runs"] == ["container-images.yml has no result"]
    github.label("status:fixes-main")
    assert merge()[0]["code"] == 0


def test_main_needs_strict_protection(github, merge):
    github.strict = False
    assert merge()[0]["code"] == 2


def test_an_old_branch_is_rebased_and_checked_again(github, merge):
    github.push("c.txt", "three\n", "main")
    (row,) = merge()
    head = git(github.remote, "rev-parse", "work")
    assert (row["code"], row["head"]) == (0, head)
    assert head != github.head
    assert head in github.merges[0]
    assert git(github.remote, "merge-base", "main", "work") == git(
        github.remote, "rev-parse", "main"
    )


def test_a_conflict_leaves_the_branch_alone(github, merge):
    github.push("b.txt", "another\n", "main")
    assert merge()[0]["code"] == 3
    assert git(github.remote, "rev-parse", "work") == github.head
    assert git(github.checkout, "worktree", "list").count("\n") == 0


def test_a_rebase_may_not_change_the_patch(github, merge, monkeypatch):
    github.push("c.txt", "three\n", "main")
    monkeypatch.setattr(merge_pr, "patch", lambda base, head: head)
    assert "patch" in merge()[0]["error"]
    assert git(github.remote, "rev-parse", "work") == github.head


@pytest.mark.parametrize(
    "change",
    [
        None,
        {"result": "fail"},
        {"partial": True},
        {"dirty": True},
        {"tree": "0" * 40},
        {"base": "0" * 40},
        {"event": "push"},
    ],
)
def test_a_draft_needs_a_full_local_run(github, merge, tmp_path, change):
    github.pull["isDraft"] = True
    if change is not None:
        receipt(github, tmp_path, **change)
    assert "receipt" in merge()[0]["error"]
    assert github.pull["isDraft"]


def test_the_result_of_another_user_counts_nothing(
    github, merge, tmp_path, monkeypatch
):
    github.pull["isDraft"] = True
    receipt(github, tmp_path)
    user = merge_pr.os.getuid()
    monkeypatch.setattr(merge_pr.os, "getuid", lambda: user + 1)
    assert "receipt" in merge()[0]["error"]


def test_a_draft_becomes_ready_and_waits_for_new_results(
    github, merge, tmp_path
):
    github.pull["isDraft"] = True
    github.checks = [("validate", APP, "skipped")]
    receipt(github, tmp_path)
    assert merge()[0]["code"] == 2
    assert not github.merges
    github.pull["isDraft"] = True
    github.ready_checks = [("validate", APP, "success")]
    assert merge()[0]["code"] == 0


def test_a_batch_goes_on_after_a_refusal(github, merge):
    rows = merge(f"4@{'0' * 40}", f"5@{github.head}")
    assert [(row["pr"], row["code"]) for row in rows] == [(4, 2), (5, 0)]


def test_two_merges_never_run_together(github, merge):
    with (github.checkout / ".git/merge-pr.lock").open("a") as lock:
        merge_pr.fcntl.flock(lock, merge_pr.fcntl.LOCK_EX)
        with pytest.raises(SystemExit, match="Another merge"):
            merge()
