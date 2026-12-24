"""Rebase approved pull requests, wait for their checks, and merge them."""

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPOSITORY = "ThreeMonth03/depositarAI"
os.environ.update(
    GH_REPO=REPOSITORY, GH_HOST="github.com", GH_PROMPT_DISABLED="1"
)
REMOTE = f"https://github.com/{REPOSITORY}.git"
HERE = Path(__file__).resolve().parent
RECEIPTS = Path("/var/tmp")
# issue-reports.yml opens an Issue when one of these fails.
MAIN_WORKFLOWS = ("ci.yml", "container-images.yml", "main-push.yml")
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
FIELDS = (
    "state,baseRefName,isDraft,isCrossRepository,labels,headRefName,"
    "headRefOid,author,body,title,closingIssuesReferences"
)
POLL_SECONDS = 15
WAIT_SECONDS = 90 * 60


class RefusedError(Exception):
    """The pull request can't be merged now."""

    def __init__(self, code, message, **details):
        super().__init__(message)
        self.result = {"code": code, "error": message, **details}


def run(*command, **options):
    return subprocess.run(
        command,
        check=True,
        capture_output=True,
        text=True,
        errors="surrogateescape",
        timeout=120,
        **options,
    ).stdout.strip()


def git(*args, **options):
    return run("git", "-c", "core.hooksPath=/dev/null", *args, **options)


def api(path, *options):
    return json.loads(run("gh", "api", f"repos/{REPOSITORY}/{path}", *options))


def require(condition, message, code=2, **details):
    if not condition:
        raise RefusedError(code, message, **details)


def view(number):
    return json.loads(run("gh", "pr", "view", str(number), "--json", FIELDS))


def check_description(pull):
    """Check who wrote the pull request, its labels, and what it closes."""
    require(
        pull["state"] == "OPEN" and pull["baseRefName"] == "main",
        "expected an open pull request for main",
    )
    # The maintainer merges those of other people and of Dependabot.
    owner = REPOSITORY.split("/")[0]
    require(
        pull["author"]["login"] == owner and not pull["isCrossRepository"],
        "expected a pull request by the owner of the repository",
    )
    labels = {label["name"] for label in pull["labels"]}
    require(
        len(labels & TYPES) == 1
        and any(label.startswith("area:") for label in labels)
        and len(labels & PRIORITIES) == 1,
        "expected one type, an area and one priority as labels",
    )
    # The required check has compared the lines with every closing word.
    lines = re.findall(r"^Closes #(\d+)\s*$", pull["body"], re.M)
    closes = {str(row["number"]) for row in pull["closingIssuesReferences"]}
    require(set(lines) == closes, f"GitHub would close {sorted(closes)}")
    return labels


def check_main(labels):
    """Hold every merge while main is red, except the one that repairs it."""
    if "status:fixes-main" in labels:
        return
    failed = []
    for workflow in MAIN_WORKFLOWS:
        newest = run("bash", str(HERE / "main-result.sh"), workflow)
        result, _, url = newest.partition(" ")
        if result != "success":
            failed.append(url or f"{workflow} has no result")
    require(not failed, "main_red", 5, runs=failed)


def fetch(ref):
    git("fetch", "--no-tags", REMOTE, ref)
    return git("rev-parse", "FETCH_HEAD")


def patch(base, head):
    difference = git("diff", "--binary", "--full-index", f"{base}...{head}")
    return git("patch-id", "--stable", input=difference + "\n").split(" ")[0]


def rebase(pull, base):
    """Put the branch on top of main, and return its new head."""
    head = pull["headRefOid"]
    if git("merge-base", base, head) == base:
        return head
    with tempfile.TemporaryDirectory() as folder:
        git("worktree", "add", "--detach", folder, head)
        try:
            git("rebase", base, cwd=folder)
            rebased = git("rev-parse", "HEAD", cwd=folder)
        except subprocess.CalledProcessError as error:
            raise RefusedError(3, "rebase conflict with main") from error
        finally:
            git("worktree", "remove", "--force", folder)
    require(
        rebased != base
        and (pull["isDraft"] or patch(base, head) == patch(base, rebased)),
        "the rebase changed the patch",
    )
    ref = f"refs/heads/{pull['headRefName']}"
    git("push", f"--force-with-lease={ref}:{head}", REMOTE, f"{rebased}:{ref}")
    return rebased


def passed_locally(tree, base):
    """Look for a full run of `make ci-dev` with exactly these files."""
    for path in RECEIPTS.glob("depositarai-ci-*/receipt.json"):
        try:
            owners = {path.lstat().st_uid, path.parent.lstat().st_uid}
            report = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        # Everyone on the machine can write into this folder.
        if owners == {os.getuid()} and (
            (report.get("tree"), report.get("base")) == (tree, base)
            and (report["result"], report["event"]) == ("pass", "pull_request")
            and not (report.get("partial") or report.get("dirty"))
        ):
            return True
    return False


def required_checks():
    """Return the name and the app of each check that main requires."""
    rules = api("branches/main/protection")
    checks = rules["required_status_checks"]
    require(
        checks["strict"] and rules["enforce_admins"]["enabled"],
        "main has to require current branches, from administrators too",
    )
    names = {row["context"]: row["app_id"] for row in checks["checks"]}
    require(names, "main requires no checks")
    return names


def wait_for_checks(head, required):
    """Wait until each required check has passed on exactly this commit."""
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        pages = api(
            f"commits/{head}/check-runs?per_page=100", "--paginate", "--slurp"
        )
        newest = {}
        rows = [row for page in pages for row in page["check_runs"]]
        for row in sorted(rows, key=lambda row: row["id"]):
            # GitHub counts a skipped check as passed, and a draft skips all.
            if row["conclusion"] != "skipped" and required.get(
                row["name"], 0
            ) in {None, -1, row["app"]["id"]}:
                newest[row["name"]] = row
        for name, row in newest.items():
            require(
                row["conclusion"] in {None, "success", "neutral"},
                f"{name}: {row['conclusion']} {row['html_url']}",
                1,
            )
        if required.keys() == newest.keys() and all(
            row["conclusion"] for row in newest.values()
        ):
            return
        time.sleep(POLL_SECONDS)
    raise RefusedError(2, f"no result of every required check on {head}")


def wait_for_head(number, pull, head):
    """Wait until GitHub shows the commit that this program pushed."""
    for _ in range(24):
        current = view(number)
        if current == pull | {"headRefOid": head}:
            return current
        time.sleep(5)
    raise RefusedError(2, "the pull request changed during the rebase")


def merge(number, approved):
    pull = view(number)
    require(
        pull["headRefOid"] == approved, "the head is not the approved commit"
    )
    check_main(check_description(pull))
    required = required_checks()
    base = fetch("refs/heads/main")
    require(
        fetch(f"refs/pull/{number}/head") == approved, "the head has changed"
    )
    head = rebase(pull, base)
    if head != approved:
        pull = wait_for_head(number, pull, head)
    tree = git("rev-parse", f"{head}^{{tree}}")
    if pull["isDraft"]:
        require(
            passed_locally(tree, base),
            f"no passing make ci-dev receipt for {head} on {base}",
            head=head,
        )
        run("gh", "pr", "ready", str(number))
        pull |= {"isDraft": False}
    wait_for_checks(head, required)
    require(view(number) == pull, "the pull request changed during the checks")
    require(fetch("refs/heads/main") == base, "main has changed", head=head)
    check_main(check_description(pull))
    run(
        *("gh", "pr", "merge", str(number), "--squash"),
        *("--match-head-commit", head, "--body", pull["body"]),
        *("--subject", f"{pull['title']} (#{number})"),
    )
    merged = json.loads(
        run("gh", "pr", "view", str(number), "--json", "state,mergeCommit")
    )
    commit = (merged["mergeCommit"] or {}).get("oid")
    require(merged["state"] == "MERGED", "GitHub has not merged it yet")
    require(
        api(f"git/commits/{commit}")["tree"]["sha"] == tree,
        f"the commit {commit} has other files than the pull request",
    )
    return {"code": 0, "head": head, "merge_commit": commit, "tree": tree}


def approval(value):
    match = re.fullmatch(r"([1-9]\d*)@([0-9a-f]{40})", value)
    if not match:
        raise argparse.ArgumentTypeError("expected NUMBER@COMMIT")
    return int(match[1]), match[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("approvals", type=approval, nargs="+")
    approvals = parser.parse_args().approvals
    first_error = 0
    with (Path(git("rev-parse", "--git-common-dir")) / "merge-pr.lock").open(
        "a"
    ) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("Another merge is running in this checkout.")
        for number, approved in approvals:
            try:
                result = merge(number, approved)
            except RefusedError as error:
                result = error.result
            except subprocess.CalledProcessError as error:
                message = error.stderr.strip() or str(error)
                result = {"code": 2, "error": message}
            except (OSError, ValueError, KeyError, TypeError) as error:
                result = {"code": 2, "error": repr(error)}
            print(json.dumps({"pr": number, **result}), flush=True)
            first_error = first_error or result["code"]
    return first_error


if __name__ == "__main__":
    sys.exit(main())
