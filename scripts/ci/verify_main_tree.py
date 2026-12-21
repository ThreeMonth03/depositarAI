"""Verify that a main squash merge preserves the tree CI tested at ready."""

import json
import os
import re
import subprocess
import sys
import time
from functools import partial
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

OID = re.compile(r"[a-f0-9]{40}")
GATES = {"validate", "private-website"}
# The runner prints the validate step environment, including its checkout.
TESTED = re.compile(r"^\S+ +EXPECTED_SHA: ([a-f0-9]{40})\r?$", re.M)
LOOKUPS = 3
RETRY_SECONDS = 10
PARITY_CONTEXT = "ci/receipt-parity"
PARITY_TRAILER = "CI-Receipt-Parity"
LOOKUP_ERRORS = (
    KeyError,
    OSError,
    TypeError,
    ValueError,
    subprocess.SubprocessError,
)


def parity_description(number, base, proof):
    return f"PR #{number} on {base}: {proof}"


def main_mode(
    request, commit, base, message, divergence_set, sleep=time.sleep
):
    # An empty variable still counts as set. Only an explicit absence permits
    # a light run. The squash trailer binds the status to this helper merge.
    if divergence_set != "false" or not OID.fullmatch(base):
        return "full"
    proof = (
        re.fullmatch(
            rf"{PARITY_TRAILER}: ([a-f0-9]{{32}})", message.splitlines()[-1]
        )
        if message
        else None
    )
    if not proof:
        return "full"
    try:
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
            latest.get("state") == "success"
            and latest["created_at"] <= pr["merged_at"]
            and latest["description"]
            == parity_description(pr["number"], base, proof[1])
        ):
            return "light"
    except LOOKUP_ERRORS as error:
        print(f"Parity lookup failed: {error}", file=sys.stderr)
    return "full"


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
