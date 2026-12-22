"""Choose the light CI run for a main push whose tree CI already tested."""

import json
import os
import re
import subprocess
import sys
import time
from functools import partial
from http.client import HTTPException
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from scripts.ci.main_workflows import FULL_PUSH_GATES

OID = re.compile(r"[a-f0-9]{40}")
# A light run skips these jobs, so each must have passed on the PR head.
READY_GATES = FULL_PUSH_GATES | {
    "container-images.yml": {"Container image security"},
}
# The runner prints the validate step environment, including its checkout.
TESTED = re.compile(r"^\S+ +EXPECTED_SHA: ([a-f0-9]{40})\r?$", re.M)
# GitHub retargets a stacked PR to main when its base branch merges.
BASE_CHANGES = {"base_ref_changed", "automatic_base_change_succeeded"}
LOOKUPS = 3
RETRY_SECONDS = 10
LOOKUP_ERRORS = (
    HTTPException,
    KeyError,
    OSError,
    TypeError,
    ValueError,
    subprocess.SubprocessError,
)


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


def require_only_pr(request, pr):
    # A merged PR disappears from its runs, so the branch must identify it.
    head = pr["head"]
    owner = quote(head["repo"]["owner"]["login"])
    query = f"head={owner}:{quote(head['ref'], safe='')}&state=all"
    rows = request(f"pulls?{query}&per_page=100", key="")
    if [row["number"] for row in rows] != [pr["number"]]:
        raise ValueError("expected one PR from the merged branch")


def require_one_base(request, number):
    # The newest run could have tested the PR against its earlier base.
    events = request(f"issues/{number}/events?per_page=100", key="")
    if any(row["event"] in BASE_CHANGES for row in events):
        raise ValueError(f"PR #{number} changed its base branch")


def matches_pr(run, pr):
    return (
        run["event"] == "pull_request"
        and run["head_sha"] == pr["head"]["sha"]
        and run["head_branch"] == pr["head"]["ref"]
        and (run["head_repository"] or {}).get("id")
        == pr["head"]["repo"]["id"]
        and all(
            row["number"] == pr["number"] and row["base"]["ref"] == "main"
            for row in run["pull_requests"]
        )
    )


def ready_gates(request, runs, pr, workflow):
    gates, path = READY_GATES[workflow], f".github/workflows/{workflow}"
    matching = [
        run for run in runs if run["path"] == path and matches_pr(run, pr)
    ]
    if not matching:
        raise ValueError(f"no {workflow} run for PR #{pr['number']}")
    # Only the newest run counts. A rerun keeps its ID and creation date.
    run = max(matching, key=lambda run: (run["run_started_at"], run["id"]))
    if run["conclusion"] != "success" or not (
        run["run_started_at"] <= run["updated_at"] <= pr["merged_at"]
    ):
        raise ValueError(f"newest {workflow} run did not pass before merge")
    attempt = f"actions/runs/{run['id']}/attempts/{run['run_attempt']}"
    jobs = {
        job["name"]: job
        for job in request(f"{attempt}/jobs?per_page=100", key="jobs")
        if job["name"] in gates and job["head_sha"] == run["head_sha"]
    }
    # A draft run can succeed while it skips or renames these jobs.
    if jobs.keys() != gates or any(
        job["conclusion"] != "success" for job in jobs.values()
    ):
        raise ValueError(f"newest {workflow} run did not pass its gates")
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


def verify_tree(request, read_log, commit, base, sleep=time.sleep):
    pushed = request(f"git/commits/{commit}")
    # A force push or a push of several commits needs its own full run.
    if [row["sha"] for row in pushed["parents"]] != [base]:
        raise ValueError("push is not one commit on the previous main")
    pr = merged_pr(request, commit, sleep)
    number, head = pr["number"], pr["head"]["sha"]
    if not OID.fullmatch(head):
        raise ValueError("invalid merged PR head commit")
    tree = pushed["tree"]["sha"]
    if request(f"git/commits/{head}")["tree"]["sha"] != tree:
        raise ValueError(f"main tree differs from the head of PR #{number}")
    require_only_pr(request, pr)
    require_one_base(request, number)
    query = urlencode(
        {"head_sha": head, "event": "pull_request", "per_page": 100}
    )
    runs = request(f"actions/runs?{query}", key="workflow_runs")
    gates = {
        workflow: ready_gates(request, runs, pr, workflow)
        for workflow in READY_GATES
    }
    validate = gates["ci.yml"]["validate"]
    if tested_tree(request, read_log, commit, pr, validate) != tree:
        raise ValueError(
            f"main tree differs from the tree CI tested for PR #{number}"
        )
    print(
        f"Verified {commit} tree {tree} against PR #{number} "
        f"head {head} (validate job {validate['id']})"
    )


def main():
    mode = "full"
    try:
        repo = os.environ["GITHUB_REPOSITORY"]
        verify_tree(
            partial(api, repo),
            partial(job_log, repo),
            os.environ["GITHUB_SHA"],
            os.environ["CI_BASE_SHA"],
        )
        mode = "light"
    except LOOKUP_ERRORS as error:
        print(f"Main tree is not verified: {error}", file=sys.stderr)
    print(f"Main push CI mode: {mode}")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
        print(f"mode={mode}", file=stream)


if __name__ == "__main__":
    main()
