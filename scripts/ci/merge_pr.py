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
from uuid import uuid4

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.ci import (
    ci_parity,
    contribution,
    main_workflows,
    verify_main_tree,
)
from scripts.ci.ci_image_dev import TEMP_ROOT
from scripts.ci.ci_image_receipt import GIT_OID, read_receipt, validate_receipt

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
DIVERGENCE_VARIABLE = "CI_RECEIPT_DIVERGENCE"
DIVERGENCE_ISSUE = 975
RECOVERY_GATES = main_workflows.FULL_PUSH_GATES | {
    "container-images.yml": {"inventory", "Container image security"},
}
PUSH_VISIBILITY_POLLS = 24
ERRORS = (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError)
PR_FIELDS = (
    "state,baseRefName,isDraft,isCrossRepository,labels,"
    "headRefName,headRefOid,author,body,title,closingIssuesReferences"
)


class Conflict(ValueError):
    """The rebase requires manual conflict resolution."""


class ChecksFailed(ValueError):
    """A required hosted check failed."""


class MainRed(ValueError):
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
    if not GIT_OID.fullmatch(info["headRefOid"]):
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
        raise MainRed(failed)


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
    if not GIT_OID.fullmatch(patch_id):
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
            if not info["isDraft"]:
                print(
                    f"PR #{number} rebased to {rebased}. "
                    "Run this command in a worktree at that SHA.\n"
                    "  make ci-dev CI_DEV_EVENT=pull_request "
                    f"CI_DEV_BASE={base}",
                    file=sys.stderr,
                    flush=True,
                )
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
            raise Conflict("rebase conflict with main") from exc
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
            return read_receipt(stream)
    finally:
        os.close(fd)


def find_receipt(tree, jobs, base):
    # The runner records scoped and skipped local checks as well.
    local = {
        name
        for name, job in jobs.items()
        if not job["container"] and "hosted" not in job
    }
    required = {
        name
        for name in local
        if jobs[name].get("workflow") == "ci"
        and jobs[name].get("scope", "workflow") in {"workflow", "pull_request"}
    }
    for _, path in sorted(receipt_paths(), reverse=True):
        try:
            report = read_local_receipt(path)
            if not (
                report.get("event") == "pull_request"
                and report["base"] == base
                and local <= report["lanes"].keys()
            ):
                continue
            validate_receipt(
                report,
                tree=tree,
                local_jobs=jobs,
                required=required
                | {
                    "network-probe",
                },
            )
        except (OSError, ValueError):
            continue
        return report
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


def latest_runs(rows, previous):
    latest = {}
    # Draft runs can be skipped even when they sort after the ready run.
    for row in sorted(
        rows,
        key=lambda run: (
            run.get("conclusion") != "skipped",
            run["created_at"],
            run["id"],
        ),
    ):
        if row["id"] not in previous:
            latest[row["workflow_id"]] = row
    return {row["check_suite_id"]: row for row in latest.values()}


def required_results(head, runs, required):
    rows = pages(f"commits/{head}/check-runs?per_page=100", "check_runs")
    latest = {}
    for row in sorted(rows, key=lambda check: check["id"]):
        name, app = row["name"], row["app"]
        if name not in required or row["head_sha"] != head:
            continue
        if required[name] not in (None, -1, app["id"]):
            continue
        if app["slug"] == "github-actions" and (
            row["check_suite"]["id"] not in runs
            or row["conclusion"] == "skipped"
        ):
            # Required repository jobs are skipped on drafts.
            continue
        latest[name] = row
    return latest


def wait_checks(number, info, previous, required):
    head = info["headRefOid"]
    deadline = time.monotonic() + 5400
    while time.monotonic() < deadline:
        runs = latest_runs(workflow_runs(number, info), previous)
        checks = required_results(head, runs, required)
        for name, row in checks.items():
            if (
                row["status"] == "completed"
                and row["conclusion"] not in PASSING
            ):
                raise ChecksFailed(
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
            return runs
        time.sleep(15)
    raise ValueError(f"timed out waiting for required checks on {head}")


def receipt_divergence(local, tree, jobs, runs, *, carried_on=None):
    expected = ci_parity.merge_workflows(jobs)
    if not expected:
        raise ValueError("manifest has no pull request receipt workflows")
    if local is None:
        return []
    by_path = {
        row["path"]: row
        for row in runs.values()
        if row["conclusion"] != "skipped"
    }
    mismatches = {
        name
        for name, lane in local["lanes"].items()
        if name not in jobs
        and name != "network-probe"
        and lane["result"] in {"pass", "fail"}
    }
    for path, names in expected.items():
        try:
            rows = ci_parity.run_rows(
                local, tree, jobs, by_path[path], carried_on=carried_on
            )
        except (OSError, ValueError, KeyError, TypeError):
            mismatches.update(names)
            mismatches.add(
                f"{Path(path).stem}: missing or invalid hosted receipt"
            )
            continue
        mismatches.update(ci_parity.mismatch_names(rows))
    return sorted(mismatches)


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


def parity_evidence(approved_head, tree, jobs, base, runs, basis):
    local = find_receipt(tree, jobs, base)
    refusal = "missing local receipt" if local is None else None
    chain = None
    if local is None and basis == "base_only_rebase":
        try:
            old_base = git("merge-base", base, approved_head)
            old_tree, old_jobs = ci_parity.source(approved_head, read_git=git)
            chain_data = (approved_head, old_tree, tree, old_base, base)
            verify_main_tree.check_chain(git, *chain_data)
            local = find_receipt(old_tree, old_jobs, old_base)
            if local is None:
                raise ValueError("missing local receipt for the approved head")
            chain = " ".join(chain_data)
            refusal = None
        except ERRORS as error:
            refusal = " ".join(detail(error).splitlines())
    mismatches = receipt_divergence(
        local, tree, jobs, runs, carried_on=base if chain else None
    )
    if chain and mismatches:
        independent = set(mismatches).intersection(
            ci_parity.IDENTITIES[field]
            for field in ("image_digest", "environment_key", "lock_digests")
        )
        if independent:
            return sorted(independent), None, None
        # Lane results from the approved tree cannot establish a divergence.
        refusal = "carried receipt disagrees with ready CI: " + ", ".join(
            mismatches
        )
        return [], None, refusal
    return mismatches, chain, refusal


def publish_parity(number, head, base, tree, *, mismatches, chain, refusal):
    if refusal is not None:
        print(
            f"PR #{number}: no CI receipt parity proof for tree {tree} "
            f"({refusal}).",
            file=sys.stderr,
            flush=True,
        )
    elif mismatches:
        record_divergence(number, head, mismatches)
    has_parity = refusal is None and not mismatches
    proof = uuid4().hex
    if chain:
        proof = f"{proof} {chain}"
    description = verify_main_tree.parity_description(number, base, proof)
    api(
        f"statuses/{head}",
        "--method",
        "POST",
        "-f",
        f"context={verify_main_tree.PARITY_CONTEXT}",
        "-f",
        f"state={'success' if has_parity else 'failure'}",
        "-f",
        f"description={description}",
    )
    return proof if has_parity else None


def merge(number, approved_head, required, result):
    info = candidate(number, approved_head=approved_head)
    require_green_main(info)
    base = fetch_main()
    head = update_head(number, info, base, result)
    result["head"] = head
    rebased = head != info["headRefOid"]
    if rebased:
        info = reread_after_push(number, info, head)
    tree, jobs = ci_parity.source(head, read_git=git)
    if info["isDraft"] and find_receipt(tree, jobs, base) is None:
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
    runs = wait_checks(number, info, previous, required)
    mismatches, chain, refusal = parity_evidence(
        approved_head, tree, jobs, base, runs, result["receipt_basis"]
    )
    if candidate(number) != (info | {"isDraft": False}):
        raise ValueError("PR metadata changed while waiting for checks")
    if fetch_main() != base or required_checks() != required:
        raise ValueError("main or its required checks changed; retry")
    require_green_main(info)
    result["receipt_divergence"] = mismatches
    proof = publish_parity(
        number,
        head,
        base,
        tree,
        mismatches=mismatches,
        chain=chain,
        refusal=refusal,
    )
    return squash(number, info, head, tree, proof=proof)


def audit_divergence(event, **record):
    # An indented JSON block keeps check IDs and old variable values verbatim
    # without turning their text into Markdown or mentions.
    return json.loads(
        api(
            f"issues/{DIVERGENCE_ISSUE}/comments",
            "--method",
            "POST",
            "-f",
            f"body={event}\n\n    {json.dumps(record, sort_keys=True)}",
        )
    )


def divergence_variable():
    return json.loads(api(f"actions/variables/{DIVERGENCE_VARIABLE}"))


def record_divergence(number, head, mismatches):
    entry = audit_divergence(
        "CI receipt divergence", pr=number, head=head, checks=mismatches
    )
    value = str(entry["id"])
    command(
        "gh",
        "variable",
        "set",
        DIVERGENCE_VARIABLE,
        "--repo",
        REPO,
        "--body",
        value,
    )
    if divergence_variable()["value"] != value:
        raise ValueError("divergence variable write could not be confirmed")


def latest_recovery_run(workflow, head, event=None):
    query = f"branch=main&head_sha={head}&per_page=1"
    events = (event,) if event else main_workflows.EVENTS
    runs = [
        run
        for trigger in events
        for run in json.loads(
            api(f"actions/workflows/{workflow}/runs?{query}&event={trigger}")
        )["workflow_runs"]
        if run["head_sha"] == head and run["event"] == trigger
    ]
    return max(runs, key=main_workflows.run_order, default=None)


def require_recovery_run(workflow, run, gates):
    if (
        not run
        or run["status"] != "completed"
        or run["conclusion"] != "success"
    ):
        raise ValueError(f"latest {workflow} recovery run has not succeeded")
    jobs = pages(main_workflows.attempt_jobs(run), "jobs") if gates else []
    successful = {
        job["name"]
        for job in jobs
        if job["status"] == "completed" and job["conclusion"] == "success"
    }
    if not gates <= successful:
        raise ValueError(
            f"latest {workflow} recovery run skipped required jobs"
        )
    return run["html_url"]


def clear_divergence(head):
    if fetch_main() != head:
        raise ValueError("clear requires the current main head")
    variable = divergence_variable()
    ci = latest_recovery_run("ci.yml", head)
    if ci is None:
        raise ValueError("no CI recovery run on the current main head")
    evidence = {
        "ci.yml": require_recovery_run("ci.yml", ci, RECOVERY_GATES["ci.yml"])
    }
    event = ci["event"]
    for workflow, gates in RECOVERY_GATES.items():
        if workflow != "ci.yml":
            run = latest_recovery_run(workflow, head, event)
            evidence[workflow] = require_recovery_run(workflow, run, gates)
    if event == "push":
        run = latest_recovery_run("main-push.yml", head, event)
        evidence["main-push.yml"] = require_recovery_run(
            "main-push.yml", run, set()
        )
    approval = audit_divergence(
        "CI receipt divergence clear approved",
        head=head,
        value=variable["value"],
        runs=evidence,
    )
    if fetch_main() != head or divergence_variable() != variable:
        raise ValueError(
            "main or the divergence variable changed during verification"
        )
    command("gh", "variable", "delete", DIVERGENCE_VARIABLE, "--repo", REPO)
    audit_divergence(
        "CI receipt divergence cleared", head=head, approval=approval["id"]
    )
    print(
        json.dumps(
            {"cleared": variable["value"], "head": head, "runs": evidence}
        )
    )
    return 0


def squash(number, info, head, tree, *, proof):
    body = info["body"]
    if proof is not None:
        body = f"{body.rstrip()}\n\n{verify_main_tree.PARITY_TRAILER}: {proof}"
    pr(
        "merge",
        number,
        "--squash",
        "--match-head-commit",
        head,
        "--subject",
        f"{info['title']} (#{number})",
        "--body",
        body,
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
        except ChecksFailed as exc:
            result.update(code=1, error=detail(exc))
        except Conflict as exc:
            result.update(code=3, error=detail(exc))
        except MainRed as exc:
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
        "prs", metavar="NUMBER@HEADSHA", type=parse_approval, nargs="*"
    )
    parser.add_argument("--clear-divergence", metavar="MAIN_SHA")
    args = parser.parse_args(argv)
    if args.clear_divergence is not None:
        if args.prs or not GIT_OID.fullmatch(args.clear_divergence):
            parser.error("--clear-divergence requires only a full main SHA")
    elif not args.prs:
        parser.error("supply PR approvals or --clear-divergence")
    try:
        common = Path(git("rev-parse", "--git-common-dir"))
        with (common / "merge-pr.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if args.clear_divergence:
                return clear_divergence(args.clear_divergence)
            return batch(args.prs)
    except BlockingIOError:
        print("Another merge helper holds the lock", file=sys.stderr)
    except ERRORS as exc:
        print(detail(exc), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
