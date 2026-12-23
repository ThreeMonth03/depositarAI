"""Rebase, verify and merge approved pull requests on protected main."""

import argparse
import fcntl
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

import tomllib

if __name__ == "__main__":
    _checkout = Path(__file__).resolve().parents[3]
    sys.path[:0] = [str(_checkout), str(_checkout / "src")]

from scripts.ci.github import contribution, main_workflows
from scripts.ci.runner.ci_image import IMAGE_ID
from scripts.ci.runner.ci_image_dev import TEMP_ROOT
from scripts.ci.runner.ci_job import COUNT_FIELDS, MANIFEST

REPO = "ThreeMonth03/depositarAI"
OWNER = REPO.split("/")[0]
REMOTE = f"https://github.com/{REPO}.git"
FETCH = ("fetch", "--no-tags", "--no-recurse-submodules", REMOTE)
# The type and priority rules from PR #984.
TYPES = {
    "accessibility",
    "bug",
    "dependencies",
    "documentation",
    "enhancement",
    "refactor",
    "research",
}
PRIORITIES = {"priority:P1", "priority:P2", "priority:P3"}
PASSING = {"success", "skipped", "neutral"}
PUSH_VISIBILITY_POLLS = 24
SHA256 = re.compile(r"[a-f0-9]{64}")
# A receipt names the commit and the environment that it used.
RECEIPT_IDENTITIES = {
    "commit": contribution.COMMIT_SHA,
    "image_tag": re.compile(rf"depositarai-ci:{SHA256.pattern}"),
    "environment_key": re.compile(
        rf"{SHA256.pattern}(?:-{SHA256.pattern}){{2}}"
    ),
}
ERRORS = (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError)
PR_FIELDS = (
    "state,baseRefName,isDraft,isCrossRepository,labels,"
    "headRefName,headRefOid,author,body,title,closingIssuesReferences"
)


class ConflictError(ValueError):
    """The rebase requires manual conflict resolution."""


class ChecksFailedError(ValueError):
    """A required hosted check failed."""


class MainRedError(ValueError):
    """A required workflow on main failed."""


def command(*args, cwd=None, stdin=None, text=True):
    env = dict(os.environ, GH_HOST="github.com", GH_PROMPT_DISABLED="1")
    output = subprocess.run(
        args,
        cwd=cwd,
        env=env,
        capture_output=True,
        input=stdin,
        text=text,
        check=True,
        timeout=120,
    ).stdout
    return output.strip() if text else output


def git(*args, **kwargs):
    return command("git", "-c", "core.hooksPath=/dev/null", *args, **kwargs)


def pr(action, number, *args):
    return command("gh", "pr", action, str(number), "-R", REPO, *args)


def api(path, *flags):
    return command("gh", "api", f"repos/{REPO}/{path}", *flags)


def pages(path, key):
    data = json.loads(api(path, "--paginate", "--slurp"))
    return [row for page in data for row in page[key]]


def required_checks():
    protection = json.loads(api("branches/main/protection"))
    policy = protection["required_status_checks"]
    admins = protection["enforce_admins"]
    if not (policy["strict"] is True and admins["enabled"] is True):
        raise ValueError("main needs strict required checks for admins")
    required = dict.fromkeys(policy["contexts"])
    required.update(
        (row["context"], row["app_id"]) for row in policy.get("checks", ())
    )
    if not required:
        raise ValueError("main has no required checks")
    return required


def check_closing_references(info):
    rows = info["closingIssuesReferences"]
    # gh pr view requests the first 100 nodes without pagination.
    if len(rows) >= 100:
        raise ValueError("closing reference list may be truncated")
    actual = {row["url"].casefold() for row in rows}
    issues = contribution.planned_closures(info["body"])
    if actual != {
        f"https://github.com/{REPO.lower()}/issues/{n}" for n in issues
    }:
        raise ValueError("GitHub closing references differ from Issue section")


def candidate(number, *, approved_head=None):
    info = json.loads(pr("view", number, "--json", PR_FIELDS))
    if approved_head is not None and info["headRefOid"] != approved_head:
        raise ValueError("PR head differs from the approved head")
    if info["state"] != "OPEN" or info["baseRefName"] != "main":
        raise ValueError("expected an open PR targeting main")
    author = (info["author"] or {}).get("login", "").casefold()
    # Third-party PRs, Dependabot included, are left to the maintainer.
    if info["isCrossRepository"] or author != OWNER.casefold():
        raise ValueError("expected a PR by the repository owner")
    if not contribution.COMMIT_SHA.fullmatch(info["headRefOid"]):
        raise ValueError("invalid head SHA")
    branch = info["headRefName"]
    if branch == "main":
        raise ValueError("cannot update main as a PR branch")
    git("check-ref-format", f"refs/heads/{branch}")
    labels = {row["name"] for row in info["labels"]}
    priorities = {name for name in labels if name.startswith("priority:")}
    if (
        len(labels & TYPES) != 1
        or not any(name.startswith("area:") and name[5:] for name in labels)
        or len(priorities) != 1
        or not priorities <= PRIORITIES
    ):
        raise ValueError("expected one type, an area and one priority label")
    issues = contribution.validate_pr(info["body"], REPO)
    if issues:
        raise ValueError("PR description: " + ", ".join(issues))
    if next(contribution.commit_closing_targets(info["title"]), None):
        raise ValueError("move closing directives from the title to Issue")
    check_closing_references(info)
    return info


def require_green_main(info):
    if any(row["name"] == "status:fixes-main" for row in info["labels"]):
        return
    failed = []
    for workflow in main_workflows.workflows():
        run = main_workflows.latest_completed(
            lambda path: json.loads(api(path)), workflow
        )
        if run and run["conclusion"] in main_workflows.FAILED:
            failed.append(run["html_url"])
    if failed:
        raise MainRedError(failed)


def fetch_main():
    git(*FETCH, "refs/heads/main")
    return git("rev-parse", "FETCH_HEAD")


def change_identity(base, head):
    revisions = f"{base}..{head}"
    diff = (
        "diff",
        "--no-renames",
        "--no-relative",
        "--no-ext-diff",
        "--no-textconv",
        "--ignore-submodules=none",
    )
    # Preserve raw paths and patch bytes, including binary file changes.
    names = git(*diff, "--name-only", "-z", revisions, "--", text=False)
    paths = set(filter(None, names.split(b"\0")))
    patch = git(
        *diff,
        "--binary",
        "--no-color",
        "--submodule=short",
        revisions,
        "--",
        text=False,
    )
    if not patch:
        return None, paths
    identity = git("patch-id", "--stable", stdin=patch, text=False)
    patch_id = identity.decode("ascii").partition(" ")[0]
    if not contribution.COMMIT_SHA.fullmatch(patch_id):
        raise ValueError("git did not report a stable patch ID")
    return patch_id, paths


def update_head(number, info, base, result):
    head, branch = info["headRefOid"], info["headRefName"]
    ref = f"refs/heads/{branch}"
    git(*FETCH, f"refs/pull/{number}/head")
    if git("rev-parse", "FETCH_HEAD") != head:
        raise ValueError("PR head changed during fetch")
    ancestor = git("merge-base", base, head)
    before = change_identity(ancestor, head)
    result["patch_id_before"] = before[0]
    if ancestor == base:
        result["patch_id_after"] = before[0]
        return head
    with tempfile.TemporaryDirectory(prefix="merge-pr-", dir=TEMP_ROOT) as d:
        checkout = Path(d) / "rebase"
        git("worktree", "add", "--detach", str(checkout), head)
        try:
            rebased = rebase(checkout, base)
            after = change_identity(base, rebased)
            result["patch_id_after"] = after[0]
            if not info["isDraft"] and before != after:
                raise ValueError("receipt_stale_after_rebase")
            if rebased == base:
                raise ValueError("rebase left no commits above main")
            lease = f"--force-with-lease={ref}:{head}"
            git("push", lease, REMOTE, f"{rebased}:{ref}")
            return rebased
        finally:
            git("worktree", "remove", "--force", str(checkout))


def rebase(checkout, base):
    try:
        git(
            "-c",
            "rerere.enabled=false",
            "rebase",
            "--no-update-refs",
            base,
            cwd=checkout,
        )
    except subprocess.CalledProcessError as exc:
        if git("diff", "--name-only", "--diff-filter=U", cwd=checkout):
            raise ConflictError("rebase conflict with main") from exc
        raise
    return git("rev-parse", "HEAD", cwd=checkout)


def receipt_paths():
    for directory in TEMP_ROOT.glob("depositarai-ci-*"):
        path = directory / "receipt.json"
        try:
            if stat.S_ISDIR(directory.lstat().st_mode):
                yield path.lstat().st_mtime_ns, path
        except OSError:
            continue


def read_local_receipt(path):
    uid = os.getuid()
    directory = os.open(
        path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    )
    try:
        info = os.fstat(directory)
        if info.st_uid != uid or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("receipt run directory must be owned and private")
        # A non-regular entry such as a FIFO must not block the lookup.
        fd = os.open(
            path.name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory,
        )
    finally:
        os.close(directory)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != uid
            or info.st_nlink != 1
            or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        ):
            raise ValueError("unsafe local receipt file")
        with open(fd, encoding="utf-8", closefd=False) as stream:
            return json.load(stream)
    finally:
        os.close(fd)


def names_its_environment(report):
    digest, locks = report["image_digest"], report["lock_digests"]
    unpublished = report["image_digest_source"] == "unpublished"
    return (
        all(
            pattern.fullmatch(report[field])
            for field, pattern in RECEIPT_IDENTITIES.items()
        )
        and (
            unpublished if digest is None else bool(IMAGE_ID.fullmatch(digest))
        )
        and "dependencies/uv.lock" in locks
        and all(SHA256.fullmatch(value) for value in locks.values())
    )


def ran_every_test(job, lane):
    runners = {suite.split("/", 1)[0] for suite in job.get("suites", ())}
    if "test_counts" not in lane:
        return not runners
    counts = lane["test_counts"]
    return counts.keys() == runners != set() and all(
        row.keys() == set(COUNT_FIELDS)
        # JSON true equals 1.
        and {type(count) for count in row.values()} == {int}
        and row["selected"] == row["executed"] > 0 == row["skipped"]
        for row in counts.values()
    )


def proves(report, tree, jobs, base):
    """Check that a run on this exact tree passed every local check."""
    lanes = report["lanes"]
    # The runner records scoped and skipped local checks as well.
    local = {
        name
        for name, job in jobs.items()
        if not job["container"] and "hosted" not in job
    }
    required = {"network-probe"} | {
        name
        for name in local
        if jobs[name].get("workflow") == "ci"
        and jobs[name].get("scope", "workflow") in {"workflow", "pull_request"}
    }
    passed = {name for name in lanes if lanes[name]["result"] == "pass"}
    return (
        report["event"] == "pull_request"
        and (report["tree"], report["base"]) == (tree, base)
        and report["result"] == "pass"
        and report.get("partial", False) is False
        and report.get("dirty", False) is False
        and names_its_environment(report)
        and local <= lanes.keys()
        and required <= passed
        and all(
            lanes[name]["result"] in {"skipped", "hosted"}
            and "test_counts" not in lanes[name]
            for name in lanes.keys() - passed
        )
        and all(
            ran_every_test(jobs.get(name, {}), lanes[name]) for name in passed
        )
    )


def find_receipt(tree, jobs, base):
    for _, path in sorted(receipt_paths(), reverse=True):
        try:
            report = read_local_receipt(path)
            if proves(report, tree, jobs, base):
                return report
        except (*ERRORS, AttributeError):
            continue
    return None


def workflow_runs(number, info):
    head, branch = info["headRefOid"], info["headRefName"]
    query = (
        f"head_sha={head}&branch={quote(branch, safe='')}&event=pull_request"
    )
    rows = pages(f"actions/runs?per_page=100&{query}", "workflow_runs")
    return [
        row
        for row in rows
        if row["head_sha"] == head
        and row["head_branch"] == branch
        and (row["head_repository"] or {}).get("full_name", "").casefold()
        == REPO.casefold()
        and {pull["number"] for pull in row["pull_requests"]} <= {number}
    ]


def latest_runs(rows, previous, checks):
    """Choose each workflow's newest run, but prefer one that checked the PR.

    A draft run skips the required jobs and can still end with success. It can
    also start in the same second as the ready run.
    """
    ran = {check["check_suite"]["id"] for check in checks}

    def order(run):
        empty = run["conclusion"] == "skipped" or (
            run["conclusion"] == "success" and run["check_suite_id"] not in ran
        )
        return not empty, run["created_at"], run["id"]

    latest = {
        row["workflow_id"]: row
        for row in sorted(rows, key=order)
        if row["id"] not in previous
    }
    return {row["check_suite_id"]: row for row in latest.values()}


def executed_checks(head, required):
    """List the required checks that were not skipped, oldest first."""
    rows = pages(f"commits/{head}/check-runs?per_page=100", "check_runs")
    return [
        row
        for row in sorted(rows, key=lambda check: check["id"])
        if row["name"] in required
        and row["head_sha"] == head
        and required[row["name"]] in (None, -1, row["app"]["id"])
        and (row["app"]["slug"], row["conclusion"])
        != ("github-actions", "skipped")
    ]


def wait_checks(number, info, previous, required):
    head = info["headRefOid"]
    deadline = time.monotonic() + 5400
    while time.monotonic() < deadline:
        # Read the runs first. The checks of a finished run then exist.
        rows = workflow_runs(number, info)
        executed = executed_checks(head, required)
        runs = latest_runs(rows, previous, executed)
        checks = {
            row["name"]: row
            for row in executed
            if row["app"]["slug"] != "github-actions"
            or row["check_suite"]["id"] in runs
        }
        for name, row in checks.items():
            if (
                row["status"] == "completed"
                and row["conclusion"] not in PASSING
            ):
                raise ChecksFailedError(
                    f"{name}: {row['conclusion']} {row['html_url']}"
                )
        if (
            runs
            and required.keys() <= checks.keys()
            and all(
                row["status"] == "completed"
                for row in (*checks.values(), *runs.values())
            )
        ):
            return
        time.sleep(15)
    raise ValueError(f"timed out waiting for required checks on {head}")


def verify_commit_messages(base, head, allowed):
    messages = git("log", "--format=%B", f"{base}..{head}", "--")
    for _, _, repository, number in contribution.commit_closing_targets(
        messages
    ):
        if int(number) not in allowed or (
            repository and repository.casefold() != REPO.casefold()
        ):
            raise ValueError("commit message would close an undeclared issue")


def reread_after_push(number, info, head):
    """Re-read the PR once GitHub reports the pushed head."""
    expected = info | {"headRefOid": head}
    # The PR view can report the old head for several seconds after a push.
    for _attempt in range(PUSH_VISIBILITY_POLLS):
        current = candidate(number)
        if current["headRefOid"] == head:
            changed = sorted(
                key for key in expected if current[key] != expected[key]
            )
            if changed:
                fields = ", ".join(changed)
                raise ValueError(
                    f"rebased PR metadata changed ({fields}); retry"
                )
            return current
        if current["headRefOid"] != info["headRefOid"]:
            raise ValueError("PR head moved after the rebase push; retry")
        time.sleep(5)
    raise ValueError("pushed PR head not visible on GitHub; retry")


def merge(number, approved_head, required, result):
    info = candidate(number, approved_head=approved_head)
    require_green_main(info)
    base = fetch_main()
    head = update_head(number, info, base, result)
    result["head"] = head
    rebased = head != info["headRefOid"]
    if rebased:
        info = reread_after_push(number, info, head)
    tree = git("rev-parse", f"{head}^{{tree}}")
    if info["isDraft"]:
        jobs = tomllib.loads(git("show", f"{head}:{MANIFEST}"))["jobs"]
        if find_receipt(tree, jobs, base) is None:
            raise ValueError(
                f"no passing make ci-dev receipt for {head} on {base}"
            )
    result["receipt_basis"] = (
        "base_only_rebase" if rebased and not info["isDraft"] else "head"
    )
    verify_commit_messages(
        base, head, contribution.planned_closures(info["body"])
    )
    previous = set()
    if info["isDraft"]:
        previous = {row["id"] for row in workflow_runs(number, info)}
        if candidate(number) != info:
            raise ValueError("PR changed before readiness")
        pr("ready", number)
    wait_checks(number, info, previous, required)
    if candidate(number) != (info | {"isDraft": False}):
        raise ValueError("PR metadata changed while waiting for checks")
    if fetch_main() != base or required_checks() != required:
        raise ValueError("main or its required checks changed; retry")
    require_green_main(info)
    return squash(number, info, head, tree)


def squash(number, info, head, tree):
    pr(
        "merge",
        number,
        "--squash",
        "--match-head-commit",
        head,
        "--subject",
        f"{info['title']} (#{number})",
        "--body",
        info["body"],
    )
    result = json.loads(pr("view", number, "--json", "state,mergeCommit"))
    if result["state"] != "MERGED" or not result["mergeCommit"]:
        raise ValueError("GitHub has not confirmed the squash merge")
    commit = result["mergeCommit"]["oid"]
    merged = json.loads(api(f"git/commits/{commit}"))
    if merged["tree"]["sha"] != tree:
        raise ValueError(f"merge commit {commit} has a different tree")
    return {"head": head, "merge_commit": commit, "tree": tree}


def detail(exc):
    error = getattr(exc, "stderr", None)
    return error.strip() if isinstance(error, str) and error else str(exc)


def batch(approvals):
    status = 0
    for number, approved_head in approvals:
        result = {"pr": number, "code": 0}
        try:
            result.update(
                merge(number, approved_head, required_checks(), result)
            )
        except ChecksFailedError as exc:
            result.update(code=1, error=detail(exc))
        except ConflictError as exc:
            result.update(code=3, error=detail(exc))
        except MainRedError as exc:
            result.update(code=5, error="main_red", runs=exc.args[0])
        except ERRORS as exc:
            result.update(code=2, error=detail(exc))
        print(json.dumps(result), flush=True)
        status = status or result["code"]
    return status


def parse_approval(value):
    match = re.fullmatch(r"([0-9]+)@([0-9a-fA-F]{40})", value)
    if not match or int(match[1]) < 1:
        raise argparse.ArgumentTypeError(
            "expected NUMBER@HEADSHA with a positive number and 40-hex SHA"
        )
    return int(match[1]), match[2].lower()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "prs", metavar="NUMBER@HEADSHA", type=parse_approval, nargs="+"
    )
    args = parser.parse_args(argv)
    try:
        common = Path(git("rev-parse", "--git-common-dir"))
        with (common / "merge-pr.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return batch(args.prs)
    except BlockingIOError:
        print("Another merge helper holds the lock", file=sys.stderr)
    except ERRORS as exc:
        print(detail(exc), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
