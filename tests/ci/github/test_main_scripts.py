"""Check the scripts that read the state of main from GitHub."""

import json
import os
import shutil
import subprocess

import pytest

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
TREE, PARENT = "a" * 40, "b" * 40
RUN = "https://github.com/a/b/actions/runs/"
RUNS = "actions/workflows/{}/runs"
CHECKS = (
    "validate",
    "private-website",
    "observability-offline",
    "Python lock audit",
    "Build reader handbook",
    "Copy-paste ratchet",
    "Container image security",
)


class GitHub:
    def __init__(self, folder):
        self.folder = folder
        (folder / "bin").mkdir()
        fake = ROOT / "tests/ci/fixtures/gh.sh"
        (folder / "bin/gh").symlink_to(fake)
        # The scripts wait for GitHub. The tests don't.
        (folder / "bin/sleep").symlink_to(shutil.which("true"))

    def save(self, path, answer):
        target = self.folder / f"{path}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(answer))

    def forget(self, path):
        (self.folder / f"{path}.json").unlink()

    def run(self, script, *args, check=True, **variables):
        path = f"{self.folder}/bin:{os.environ['PATH']}"
        return subprocess.run(
            ["bash", f"scripts/ci/github/{script}", *args],
            cwd=ROOT,
            env={
                **os.environ,
                "PATH": path,
                "GH_REPO": "a/b",
                "ANSWERS": str(self.folder),
                **variables,
            },
            check=check,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def asked(self, path):
        return path in (self.folder / "calls").read_text()

    def changes(self):
        path = self.folder / "changes"
        text = path.read_text() if path.exists() else ""
        path.unlink(missing_ok=True)
        return text


@pytest.fixture
def github(tmp_path):
    return GitHub(tmp_path)


def row(number, conclusion, *, event="push", attempt=1):
    return {
        "id": number,
        "html_url": f"{RUN}{number}",
        "event": event,
        "status": "completed" if conclusion else "in_progress",
        "conclusion": conclusion,
        "run_attempt": attempt,
    }


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([row(2, "success"), row(1, "failure")], "success 2"),
        ([row(2, "failure"), row(1, "success")], "failure 2"),
        ([row(2, "timed_out"), row(1, "success")], "timed_out 2"),
        ([row(2, "cancelled"), row(1, "success")], "cancelled 2"),
        ([row(2, "failure", event="schedule")], "failure 2"),
        # These say nothing about main, so the run before them counts.
        ([row(2, None), row(1, "failure")], "failure 1"),
        (
            [row(2, "success", event="workflow_dispatch"), row(1, "failure")],
            "failure 1",
        ),
        # Someone has started a failed run again.
        ([row(2, None, attempt=2), row(1, "success")], "in_progress 2"),
        ([], ""),
    ],
)
def test_the_newest_finished_run_counts(github, rows, expected):
    github.save(RUNS.format("main-push.yml"), {"workflow_runs": rows})
    result = github.run("main-result.sh", "main-push.yml").stdout.strip()
    assert result == expected.replace(" ", f" {RUN}")


def test_a_run_of_ci_that_repeated_nothing_proves_nothing(github):
    rows = [row(3, "success"), row(2, "success"), row(1, "failure")]
    github.save(RUNS.format("ci.yml"), {"workflow_runs": rows})
    for number, conclusion in ((3, "skipped"), (2, "success")):
        jobs = [{"name": "validate", "conclusion": conclusion}]
        github.save(f"actions/runs/{number}/jobs", {"jobs": jobs})
    result = github.run("main-result.sh", "ci.yml")
    assert result.stdout == f"success {RUN}2\n"


def test_a_missing_answer_is_an_error_and_not_a_green_main(github):
    with pytest.raises(subprocess.CalledProcessError):
        github.run("main-result.sh", "ci.yml")


@pytest.fixture
def merged(github):
    """Save a commit of main with the files of its tested pull request."""
    pull = {
        "number": 5,
        "merge_commit_sha": "m",
        "base": {"ref": "main"},
        "head": {"sha": "h"},
    }
    github.save("commits/m/pulls", [pull])
    github.save("commits/h/pulls", [pull])
    for commit in "mh":
        parents = [{"sha": PARENT}]
        answer = {"tree": {"sha": TREE}, "parents": parents}
        github.save(f"git/commits/{commit}", answer)
    github.save(f"compare/{PARENT}...h", {"behind_by": 0})
    github.save("issues/5/events", [{"event": "labeled"}])
    paths = ("container-images.yml", "ci.yml", "contribution.yml")
    runs = [
        {"path": f".github/workflows/{path}", "check_suite_id": number}
        for number, path in enumerate(paths, 1)
    ]
    github.save("actions/runs", {"workflow_runs": runs})
    save_checks(github, {})
    return github


def save_checks(github, changed, *others):
    rows = [
        {
            "id": number,
            "name": name,
            "conclusion": conclusion,
            "check_suite": {"id": 1 if name == CHECKS[-1] else 2},
        }
        for name in CHECKS
        for number, conclusion in enumerate(changed.get(name, ["success"]))
    ]
    github.save("commits/h/check-runs", {"check_runs": [*rows, *others]})


def light(github):
    script = "tested-before-merge.sh"
    return not github.run(script, check=False, GITHUB_SHA="m").returncode


def test_a_tested_pull_request_needs_no_second_run(merged):
    assert light(merged)
    save_checks(merged, {"validate": ["skipped", "failure", "success"]})
    assert light(merged)
    save_checks(merged, {"validate": ["success", "skipped"]})
    assert light(merged)


@pytest.mark.parametrize("name", CHECKS)
@pytest.mark.parametrize(
    "results", [[], ["failure"], ["skipped"], [None], ["success", "failure"]]
)
def test_each_check_must_have_passed(merged, name, results):
    save_checks(merged, {name: results})
    assert not light(merged)


# The workflow that checks the description has suite 3. Suite 4 is of an app.
@pytest.mark.parametrize("suite", [3, 4])
def test_only_the_checks_of_the_two_workflows_count(merged, suite):
    other = {"id": 9, "name": "validate", "check_suite": {"id": suite}}
    save_checks(merged, {}, {**other, "conclusion": "failure"})
    assert light(merged)
    for own in ([], ["failure"]):
        save_checks(
            merged, {"validate": own}, {**other, "conclusion": "success"}
        )
        assert not light(merged)


@pytest.mark.parametrize(
    ("path", "answer"),
    [
        ("commits/m/pulls", []),
        ("actions/runs", {"workflow_runs": []}),
        ("git/commits/h", {"tree": {"sha": "c" * 40}}),
        (f"compare/{PARENT}...h", {"behind_by": 1}),
        ("commits/h/pulls", [{"head": {"sha": "h"}}] * 2),
        ("issues/5/events", [{"event": "base_ref_changed"}]),
    ],
)
def test_other_files_or_another_base_need_a_full_run(merged, path, answer):
    merged.save(path, answer)
    assert not light(merged)


@pytest.mark.parametrize(
    "paths",
    [
        ["commits/m/pulls"],
        ["git/commits/m", "git/commits/h"],
        [f"compare/{PARENT}...h"],
        ["commits/h/pulls"],
        ["issues/5/events"],
        ["actions/runs"],
        ["commits/h/check-runs"],
    ],
)
def test_a_missing_answer_needs_a_full_run(merged, paths):
    for path in paths:
        merged.forget(path)
    assert not light(merged)


def test_two_answers_without_a_tree_are_not_the_same_files(merged):
    for commit in "mh":
        merged.save(f"git/commits/{commit}", {"parents": [{"sha": PARENT}]})
    assert not light(merged)


def alert(github, result, issues):
    rows = [row(9, result, attempt=2)]
    github.save(RUNS.format("main-push.yml"), {"workflow_runs": rows})
    # GitHub calls a job that exceeded its time limit cancelled.
    bad = "cancelled" if result == "cancelled" else "failure"
    failed = {
        "name": "scan (web)",
        "conclusion": bad,
        "steps": [
            {"name": "Build", "conclusion": "success"},
            {"name": "Scan", "conclusion": bad},
        ],
    }
    passed = {"name": "lint", "conclusion": "success"}
    github.save("actions/runs/9/jobs", {"jobs": [failed, passed]})
    other = {"number": 3, "state": "open", "title": "Main is failing · CI"}
    title = "Main is failing · Main push"
    issues = [
        {"number": 4, "state": state, "title": title} for state in issues
    ]
    github.save("issues", [other, *issues])
    github.run(
        "main-alert.sh",
        WORKFLOW_NAME="Main push",
        WORKFLOW_PATH=".github/workflows/main-push.yml",
    )
    assert github.asked("actions/workflows/main-push.yml/runs")
    return github.changes()


@pytest.mark.parametrize("result", ["failure", "cancelled"])
def test_a_red_main_opens_one_issue(github, result):
    created = alert(github, result, [])
    assert created.startswith("issues: title=Main is failing · Main push")
    assert "- **scan (web)** · Scan\n" in created.replace(" labels", "\n")
    assert "lint" not in created
    assert f"({RUN}9)" in created
    for state in ("open", "closed"):
        changed = alert(github, "timed_out", [state])
        assert changed.startswith("issues/4: PATCH state=open body=")


def test_a_green_main_closes_its_issue(github):
    comment, close = alert(github, "success", ["open"]).splitlines()
    assert comment.startswith("issues/4/comments: body=[Main push is green]")
    assert close == "issues/4: PATCH state=closed state_reason=completed"
    for state in ([], ["closed"]):
        (github.folder / "calls").unlink()
        assert not alert(github, "success", state)
        assert github.asked("issues?state=all")


def test_a_repeated_run_without_a_result_changes_no_issue(github):
    assert not alert(github, None, ["open"])
    assert not alert(github, None, [])
