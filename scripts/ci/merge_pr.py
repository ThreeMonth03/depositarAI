"""Process coordinator-approved PRs in order on protected main."""

import argparse
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

REPO = "ThreeMonth03/depositarAI"
REMOTE = f"https://github.com/{REPO}.git"
# The existing type and priority rules from PR #984.
TYPES = set(
    "accessibility bug dependencies documentation enhancement "
    "refactor research".split()
)
PRIORITIES = {"priority:P1", "priority:P2", "priority:P3"}
PASSING = {"success", "skipped", "neutral"}
ERRORS = (OSError, subprocess.SubprocessError, ValueError)


def command(*args, cwd=None):
    env = dict(os.environ, GH_HOST="github.com", GH_PROMPT_DISABLED="1")
    return subprocess.run(
        args,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    ).stdout.strip()


def git(*args, cwd=None):
    return command("git", "-c", "core.hooksPath=/dev/null", *args, cwd=cwd)


def pr(action, number, *args):
    return command("gh", "pr", action, str(number), "-R", REPO, *args)


def api(path, *flags):
    return command("gh", "api", f"repos/{REPO}/{path}", *flags)


def pages(path, key):
    data = json.loads(api(path, "--paginate", "--slurp"))
    return [row for page in data for row in page[key]]


def required_checks():
    protection = json.loads(api("branches/main/protection"))
    checks = protection.get("required_status_checks") or {}
    contexts = set(checks.get("contexts") or ())
    admins = protection.get("enforce_admins") or {}
    strict = checks.get("strict") is True
    if not (contexts and strict and admins.get("enabled") is True):
        raise ValueError(
            "main needs strict required checks enforced for admins"
        )
    # Other apps can report on the test merge commit. GitHub enforces those.
    external = {
        row["context"]
        for row in checks.get("checks", ())
        if row.get("app_id") not in (None, -1, 15368)  # GitHub Actions
    }
    return contexts - external


def candidate(number):
    fields = "state,baseRefName,isDraft,isCrossRepository,labels,"
    fields += "headRefName,headRefOid,author"
    info = json.loads(pr("view", number, "--json", fields))
    if info["state"] != "OPEN" or info["baseRefName"] != "main":
        raise ValueError("expected an open PR targeting main")
    dependabot = (info["author"] or {}).get("login") == "app/dependabot"
    if info["isCrossRepository"] or info["isDraft"] == dependabot:
        raise ValueError("expected a local draft or a ready Dependabot PR")
    if dependabot:
        return info["headRefName"], info["headRefOid"], dependabot
    labels = {label["name"] for label in info["labels"]}
    priorities = {name for name in labels if name.startswith("priority:")}
    has_area = any(
        name.startswith("area:") and name[5:].strip() for name in labels
    )
    if not has_area or len(labels & TYPES) != 1:
        raise ValueError("expected one type label and an area label")
    if len(priorities) != 1 or not priorities <= PRIORITIES:
        raise ValueError("expected one priority label (P1, P2 or P3)")
    return info["headRefName"], info["headRefOid"], dependabot


def update_head(number, branch, head, dependabot):
    ref = f"refs/heads/{branch}"
    if branch == "main":
        raise ValueError("cannot update main as a PR branch")
    fetch = ("fetch", "--no-tags", "--no-recurse-submodules", REMOTE)
    git(*fetch, "refs/heads/main")
    base = git("rev-parse", "FETCH_HEAD")
    git(*fetch, f"refs/pull/{number}/head")
    if git("rev-parse", "FETCH_HEAD") != head:
        raise ValueError("PR head changed during fetch")
    if git("merge-base", base, head) == base:
        return head
    if dependabot:
        pr("comment", number, "--body", "@dependabot rebase")
        raise ValueError("waiting for Dependabot to rebase")
    with tempfile.TemporaryDirectory(prefix="merge-pr-") as directory:
        checkout = Path(directory) / "rebase"
        git("worktree", "add", "--detach", str(checkout), head)
        try:
            git("rebase", "--no-update-refs", base, cwd=checkout)
            rebased = git("rev-parse", "HEAD", cwd=checkout)
            if rebased == base:
                raise ValueError("rebase left no commits above main")
            lease = f"--force-with-lease={ref}:{head}"
            git("push", lease, REMOTE, f"{rebased}:{ref}")
            return rebased
        finally:
            git("worktree", "remove", "--force", str(checkout))


def workflow_runs(number, branch, head):
    query = (
        f"head_sha={head}&branch={quote(branch, safe='')}&event=pull_request"
    )
    rows = pages(f"actions/runs?per_page=100&{query}", "workflow_runs")
    return {
        row["check_suite_id"]: row
        for row in rows
        if row["head_sha"] == head
        and row["head_branch"] == branch
        and {pull["number"] for pull in row["pull_requests"]} == {number}
    }


def cancel_siblings(runs, failed):
    for suite, run in runs.items():
        if suite == failed or run["status"] == "completed":
            continue
        endpoint = f"actions/runs/{run['id']}/cancel"
        try:
            api(endpoint, "--method", "POST")
        except ERRORS as exc:
            print(f"Cancel {endpoint}: {detail(exc)}", file=sys.stderr)


def failed_check(number, rows, runs):
    for row in rows:
        if row["status"] == "completed" and row["conclusion"] not in PASSING:
            message = f"#{number} {row['name']} ({row['conclusion']})"
            print(message, row["html_url"], file=sys.stderr, flush=True)
            suite = row.get("check_suite_id") or row["check_suite"]["id"]
            cancel_siblings(runs, suite)
            return True
    return False


def wait_checks(number, branch, head, previous, required):
    deadline = time.monotonic() + 5400
    path = f"commits/{head}/check-runs?per_page=100"
    while time.monotonic() < deadline:
        runs = {
            suite: run
            for suite, run in workflow_runs(number, branch, head).items()
            if suite not in previous
        }
        checks = [
            row
            for row in pages(path, "check_runs")
            if row["head_sha"] == head
            and (row.get("check_suite") or {}).get("id") in runs
        ]
        rows = [*checks, *runs.values()]
        if failed_check(number, rows, runs):
            return False
        passed = {
            row["name"] for row in checks if row["conclusion"] == "success"
        }
        pending = any(row["status"] != "completed" for row in rows)
        if passed and required <= passed and not pending:
            return True
        time.sleep(15)
    raise ValueError(f"timed out waiting for successful checks on {head}")


def merge(number, required):
    branch, old, dependabot = candidate(number)
    head = update_head(number, branch, old, dependabot)
    if head != old and candidate(number) != (branch, head, dependabot):
        raise ValueError("rebased head is not visible on GitHub")
    previous = () if dependabot else workflow_runs(number, branch, head)
    if not dependabot:
        pr("ready", number)
    if not wait_checks(number, branch, head, previous, required):
        if not dependabot:
            pr("ready", number, "--undo")
        return False
    try:
        pr("merge", number, "--squash", "--match-head-commit", head)
    except ERRORS as exc:
        print(f"#{number}: {detail(exc)}", file=sys.stderr)
        try:
            cancel_siblings(workflow_runs(number, branch, head), None)
        finally:
            if not dependabot:
                pr("ready", number, "--undo")
        return False
    return True


def detail(exc):
    error = getattr(exc, "stderr", None)
    return error.strip() if isinstance(error, str) and error else str(exc)


def batch(numbers):
    required = required_checks()
    failed = False
    for number in numbers:
        try:
            failed |= not merge(number, required)
        except ERRORS as exc:
            print(f"#{number}: {detail(exc)}", file=sys.stderr)
            failed = True
    return int(failed)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prs", metavar="PR", type=int, nargs="+")
    args = parser.parse_args(argv)
    if min(args.prs) < 1:
        parser.error("PR numbers must be positive")
    try:
        common = Path(git("rev-parse", "--git-common-dir"))
        with (common / "merge-pr.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return batch(args.prs)
    except BlockingIOError:
        print("Another merge helper holds the lock", file=sys.stderr)
    except ERRORS as exc:
        print(detail(exc), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
