"""Verify that a main squash merge preserves the tree CI tested at ready."""

import json
import os
import re
import subprocess
import sys
import time
from fnmatch import fnmatchcase
from functools import partial
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from scripts.ci.ci_image import ENVIRONMENT_INPUTS

OID = re.compile(r"[a-f0-9]{40}")
GATES = {"validate", "private-website"}
# The runner prints the validate step environment, including its checkout.
TESTED = re.compile(r"^\S+ +EXPECTED_SHA: ([a-f0-9]{40})\r?$", re.M)
LOOKUPS = 3
RETRY_SECONDS = 10
PARITY_CONTEXT = "ci/receipt-parity"
PARITY_TRAILER = "CI-Receipt-Parity"
PARITY_PROOF = re.compile(
    rf"{PARITY_TRAILER}: ([a-f0-9]{{32}})((?: {OID.pattern}){{5}})?"
)
LOOKUP_ERRORS = (
    KeyError,
    OSError,
    TypeError,
    ValueError,
    subprocess.SubprocessError,
)


def parity_description(number, base, proof):
    if " " in proof:
        proof = sha256(proof.encode("ascii")).hexdigest()
    return f"PR #{number} on {base}: {proof}"


def chain_git(*args, text=True):
    output = subprocess.run(
        ["git", *args], capture_output=True, check=True, timeout=90
    ).stdout
    return output.decode("ascii").strip() if text else output


def chain_input_rule(path):
    name = path.rsplit(b"/", 1)[-1]
    rules = (
        ("top-level dot path", path.startswith(b".")),
        ("repository root file", name == path),
        ("pytest configuration", name == b"conftest.py"),
        ("tool configuration", fnmatchcase(name, b"*.config.*")),
        ("TypeScript configuration", fnmatchcase(name, b"tsconfig*.json")),
        ("package manifest", name == b"package.json"),
        (
            "lock file",
            re.search(rb"(?:^|[._-])lock(?:file|b)?(?:[._-]|$)", name.lower())
            or name in (b"go.sum", b"npm-shrinkwrap.json"),
        ),
        ("dependencies", path.startswith(b"dependencies/")),
        ("lane manifest or runner", path.startswith(b"scripts/ci/")),
        ("CI image recipe", path.startswith(b"deploy/docker/ci/")),
        (
            "CI environment input",
            Path(os.fsdecode(path)) in ENVIRONMENT_INPUTS,
        ),
    )
    return next((rule for rule, matches in rules if matches), None)


def check_chain(git, head, receipt_tree, merge_tree, old_base, new_base):
    if git("rev-parse", "--verify", f"{head}^{{tree}}") != receipt_tree:
        raise ValueError("chain receipt tree differs from the approved head")
    if old_base == new_base or git("merge-base", new_base, head) != old_base:
        raise ValueError("chain old base differs from the Git merge base")
    # Raw diffs preserve blob IDs, modes and paths, including binary changes.
    diff = (
        "diff",
        "--no-renames",
        "--no-relative",
        "--ignore-submodules=none",
    )
    old_patch = git(
        *diff,
        "--raw",
        "--no-abbrev",
        "-z",
        old_base,
        receipt_tree,
        "--",
        text=False,
    )
    new_patch = git(
        *diff,
        "--raw",
        "--no-abbrev",
        "-z",
        new_base,
        merge_tree,
        "--",
        text=False,
    )
    if not old_patch or old_patch != new_patch:
        raise ValueError("chain PR patch differs after rebase")
    pr_paths = old_patch.split(b"\0")[1::2]
    base_paths = git(
        "log",
        "--format=",
        "--name-only",
        "--no-renames",
        "--no-relative",
        "--ignore-submodules=none",
        "--diff-merges=first-parent",
        "-z",
        f"{old_base}..{new_base}",
        "--",
        text=False,
    ).split(b"\0")
    if not set(base_paths).isdisjoint(pr_paths):
        raise ValueError("chain base touched a PR file")
    for path in filter(None, base_paths):
        if rule := chain_input_rule(path):
            raise ValueError(
                f"chain base touched a CI input ({rule}): {path!r}"
            )


def verify_chain(commit, base, chain):
    head, _, merge_tree, _, new_base = chain
    if (
        new_base != base
        or chain_git("rev-parse", "--verify", f"{commit}^{{tree}}")
        != merge_tree
    ):
        raise ValueError("chain merged tree or base differs from the push")
    # The approved head may no longer be advertised after the force push.
    fetch = ("fetch", "--no-tags", "--no-recurse-submodules")
    if chain_git("rev-parse", "--is-shallow-repository") == "true":
        chain_git(*fetch, "--unshallow", "origin", commit, head)
    else:
        try:
            chain_git("cat-file", "-e", f"{head}^{{commit}}")
        except subprocess.CalledProcessError:
            chain_git(*fetch, "origin", head)
    if chain_git("show", "-s", "--format=%P", commit) != new_base:
        raise ValueError("chain new base differs from the squash parent")
    check_chain(chain_git, *chain)


def require_parity_status(request, commit, base, proof, sleep):
    pr = merged_pr(request, commit, sleep)
    head = pr["head"]["sha"]
    if not OID.fullmatch(head):
        raise ValueError("invalid merged PR head commit")
    statuses = request(f"commits/{head}/statuses?per_page=100", key="")
    # GitHub returns newest first, including superseded statuses.
    latest = next(
        (row for row in statuses if row["context"] == PARITY_CONTEXT), {}
    )
    if (
        latest.get("state") != "success"
        or latest["created_at"] > pr["merged_at"]
        or latest["description"]
        != parity_description(pr["number"], base, proof)
    ):
        raise ValueError("no matching pre-merge parity status")


def main_mode(
    request, commit, base, message, divergence_set, sleep=time.sleep
):
    # An empty variable still counts as set. Only an explicit absence permits
    # a light run. The squash trailer binds the status to this helper merge.
    try:
        if divergence_set != "false":
            raise ValueError(
                "divergence flag is present or its state is unknown"
            )
        if not OID.fullmatch(base):
            raise ValueError("invalid push base")
        proof = (
            PARITY_PROOF.fullmatch(message.splitlines()[-1])
            if message
            else None
        )
        if proof is None:
            raise ValueError("missing or invalid parity trailer")
        require_parity_status(
            request,
            commit,
            base,
            proof[0].removeprefix(f"{PARITY_TRAILER}: "),
            sleep,
        )
        if proof[2]:
            verify_chain(commit, base, proof[2].split())
    except LOOKUP_ERRORS as error:
        print(
            "Full main CI:", " ".join(str(error).splitlines()), file=sys.stderr
        )
        return "full"
    return "light"


def api(repo, path, *, key=None):
    args = ["gh", "api", f"repos/{repo}/{path}"]
    if key is not None:
        args.extend(("--paginate", "--slurp"))
    output = json.loads(subprocess.check_output(args, timeout=30))
    if key is None:
        return output
    return [
        row for page in output for row in (page if key == "" else page[key])
    ]


def job_log(repo, job):
    server = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    request = Request(f"{server}/repos/{repo}/actions/jobs/{job}/logs")
    # The log redirect target must not receive the repository token.
    token = os.environ["GH_TOKEN"]
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urlopen(request, timeout=30) as response:
        return response.read(64 * 1024**2).decode("utf-8", "replace")


def merged_pr(request, commit, sleep=time.sleep):
    for attempt in range(LOOKUPS):
        if attempt:
            # GitHub can index the commit-to-PR association after the push.
            sleep(RETRY_SECONDS)
        matches = [
            row
            for row in request(f"commits/{commit}/pulls?per_page=100", key="")
            if row["merge_commit_sha"] == commit
            and row["base"]["ref"] == "main"
            and row["merged_at"]
        ]
        if matches:
            break
    if len(matches) != 1:
        raise ValueError("expected one merged main PR for the push commit")
    return matches[0]


def matches_pr(run, pr):
    # GitHub may omit pull_requests after the PR has merged.
    return (
        run["event"] == "pull_request"
        and run["head_sha"] == pr["head"]["sha"]
        and run["head_branch"] == pr["head"]["ref"]
        and (run["head_repository"] or {}).get("id")
        == pr["head"]["repo"]["id"]
        and run["created_at"] <= pr["merged_at"]
        and all(
            row["number"] == pr["number"] and row["base"]["ref"] == "main"
            for row in run["pull_requests"]
        )
    )


def gate_jobs(request, run, merged_at):
    # A rerun after merging must not replace the earlier evidence.
    for attempt in range(run["run_attempt"], 0, -1):
        path = f"actions/runs/{run['id']}/attempts/{attempt}/jobs?per_page=100"
        jobs = {
            job["name"]: job
            for job in request(path, key="jobs")
            if job["name"] in GATES
            and job["head_sha"] == run["head_sha"]
            and job["status"] == "completed"
            and job["completed_at"] <= merged_at
        }
        if jobs.keys() == GATES:
            return jobs
    return None


def latest_gates(request, runs, pr):
    finished = [
        (run["created_at"], run["id"], jobs)
        for run in runs
        if matches_pr(run, pr)
        and (jobs := gate_jobs(request, run, pr["merged_at"]))
    ]
    if not finished:
        raise ValueError(f"no completed ready CI gates for PR #{pr['number']}")
    *_, jobs = max(finished, key=lambda row: row[:2])
    if any(job["conclusion"] != "success" for job in jobs.values()):
        raise ValueError(
            f"latest ready CI gates failed for PR #{pr['number']}"
        )
    return jobs


def tested_tree(request, read_log, commit, pr, validate):
    recorded = set(TESTED.findall(read_log(validate["id"])))
    if len(recorded) != 1:
        raise ValueError("validate log must record one tested commit")
    tested = request(f"git/commits/{recorded.pop()}")
    parents = [row["sha"] for row in tested["parents"]]
    if len(parents) != 2 or parents[1] != pr["head"]["sha"]:
        raise ValueError("CI did not test a merge of the PR head")
    # Main is linear, so a base on main is an ancestor of the push commit.
    comparison = request(f"compare/{parents[0]}...{commit}?per_page=1")
    if comparison["status"] != "ahead":
        raise ValueError("CI tested the PR on a base outside main")
    return tested["tree"]["sha"]


def verify_tree(request, read_log, commit, merge_tree, sleep=time.sleep):
    pr = merged_pr(request, commit, sleep)
    head = pr["head"]["sha"]
    if not OID.fullmatch(head):
        raise ValueError("invalid merged PR head commit")
    query = urlencode(
        {"head_sha": head, "event": "pull_request", "per_page": 100}
    )
    runs = request(
        f"actions/workflows/ci.yml/runs?{query}", key="workflow_runs"
    )
    gates = latest_gates(request, runs, pr)
    tree = tested_tree(request, read_log, commit, pr, gates["validate"])
    if merge_tree != tree:
        raise ValueError(
            f"main tree differs from the tree CI tested for PR #{pr['number']}"
        )
    print(
        f"Verified {commit} tree {merge_tree} against PR #{pr['number']} "
        f"head {head} (validate job {gates['validate']['id']})"
    )


def git_revision(revision):
    return subprocess.check_output(
        ["git", "rev-parse", "--verify", revision], text=True, timeout=10
    ).strip()


def main():
    try:
        commit = os.environ["GITHUB_SHA"]
        if git_revision("HEAD") != commit:
            raise ValueError("checkout differs from the push commit")
        repo = os.environ["GITHUB_REPOSITORY"]
        request = partial(api, repo)
        mode = main_mode(
            request,
            commit,
            os.environ.get("CI_BASE_SHA", ""),
            subprocess.check_output(
                ["git", "log", "-1", "--format=%B"], text=True, timeout=10
            ).strip(),
            os.environ.get("CI_DIVERGENCE_SET"),
        )
        print(f"Main push CI mode: {mode}")
        if output := os.environ.get("GITHUB_OUTPUT"):
            with Path(output).open("a", encoding="utf-8") as stream:
                print(f"mode={mode}", file=stream)
        if os.environ.get("CI_VERIFY_MAIN_TREE") == "false":
            return 0
        verify_tree(
            request,
            partial(job_log, repo),
            commit,
            git_revision("HEAD^{tree}"),
        )
    except LOOKUP_ERRORS as error:
        print(f"Main tree verification failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
