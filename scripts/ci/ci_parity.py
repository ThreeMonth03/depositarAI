"""Compare a local ci-dev receipt with hosted CI receipt artifacts."""

import argparse
import subprocess
import sys
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import fill

import tomllib

from scripts.ci.ci_image import ROOT
from scripts.ci.ci_image_dev import COVERAGE_LANE, TEMP_ROOT, git
from scripts.ci.ci_image_receipt import (
    RAN,
    hosted_skip,
    load_receipt,
    outcome,
    validate_receipt,
)
from scripts.ci.ci_invocation import DISPATCH_INPUTS
from scripts.ci.ci_job import MANIFEST, invocation, shell_argv

IDENTITIES = {
    "commit": "Commit",
    "image_tag": "Image key",
    "image_digest": "Image digest",
    "environment_key": "Environment key",
    "lock_digests": "Lock digests",
    "base": "Comparison base",
}
MATCHED_PASS = "local pass, hosted pass"

Row = tuple[str, str, str]


def download_receipts(
    run_id: str, directory: Path, attempt: int | None = None
) -> None:
    """Download only receipt artifacts from the specified workflow run."""
    try:
        subprocess.run(
            [
                "gh",
                "run",
                "download",
                run_id,
                "--pattern",
                "ci-receipt-*"
                if attempt is None
                else f"ci-receipt-*-attempt-{attempt}",
                "--dir",
                str(directory),
            ],
            cwd=ROOT,
            check=True,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("could not download hosted receipts") from error


def hosted_receipts(directory: Path) -> list[dict]:
    paths = sorted(
        path
        for path in directory.rglob("receipt.json")
        if not path.is_symlink() and path.is_file()
    )
    if not paths:
        raise ValueError("no hosted receipt.json artifacts found")
    return [load_receipt(path) for path in paths]


def legacy_hosted_events(commit: str, jobs: dict, read_git) -> None:
    """Apply declarations to pre-policy receipts with identical workflows."""
    if any("hosted_events" in job for job in jobs.values()):
        return
    current = tomllib.loads(read_git("show", f"HEAD:{MANIFEST}"))["jobs"]
    for name, job in jobs.items():
        entry = current.get(name, {})
        if "hosted_events" not in entry or any(
            job.get(key) != entry[key] for key in ("workflow", "job", "step")
        ):
            continue
        path = f".github/workflows/{entry['workflow']}.yml"
        if not read_git("diff", "--name-only", commit, "HEAD", "--", path):
            job["hosted_events"] = entry["hosted_events"]
            job["hosted_event_guard"] = entry.get("hosted_event_guard")


def source(commit: str, *, read_git=None) -> tuple[str, dict]:
    if read_git is None:
        read_git = partial(git, ROOT)
    try:
        if read_git("rev-parse", "--verify", f"{commit}^{{commit}}") != commit:
            raise ValueError("receipt commit does not name a Git commit")
        tree = read_git("rev-parse", f"{commit}^{{tree}}")
        jobs = tomllib.loads(read_git("show", f"{commit}:{MANIFEST}"))["jobs"]
        legacy_hosted_events(commit, jobs, read_git)
    except subprocess.CalledProcessError as error:
        raise ValueError("receipt commit or manifest unavailable") from error
    return tree, jobs


def identity_rows(
    local: dict,
    hosted: list[dict],
    tree: str,
    *,
    at_merge: bool = False,
    carried_on: str | None = None,
) -> list[Row]:
    rows = []
    sources = [(local, local["tree"] if carried_on else tree)]
    sources.extend((report, tree) for report in hosted)
    for number, (report, expected_tree) in enumerate(sources):
        try:
            validate_receipt(report, tree=expected_tree, allow_failures=True)
        except ValueError as error:
            side = f"Hosted {number}" if number else "Local"
            rows.append((f"{side} tree", "mismatch", str(error)))
    if not rows:
        rows.append(("Tree", "match", "Clean source tree"))
    # GitHub checks out a synthetic merge commit on pull_request. At merge
    # the gate already pins the run to the reviewed head and checks the tree.
    values = {field: local[field] for field in IDENTITIES}
    if at_merge:
        values["base"] = carried_on or values["base"]
        values["commit"] = hosted[0]["commit"]
        rows.append(_registry_image_row(local, hosted))
        del values["image_digest"]
    else:
        del values["base"]
    rows.extend(
        _identity_row(field, value, hosted) for field, value in values.items()
    )
    return rows


def _registry_image_row(local: dict, hosted: list[dict]) -> Row:
    expected = local["image_digest"]
    if local.get("image_digest_source") != "registry":
        expected = None
    affected = [
        report
        for report in hosted
        if expected is None
        or report.get("image_digest_source") != "registry"
        or report["image_digest"] != expected
    ]
    return _identity_result("image_digest", affected)


def _identity_row(field: str, expected: object, hosted: list[dict]) -> Row:
    affected = [report for report in hosted if report[field] != expected]
    return _identity_result(field, affected)


def _identity_result(field: str, affected: list[dict]) -> Row:
    label = IDENTITIES[field]
    if not affected:
        return label, "match", ""
    ids = sorted({name for report in affected for name in report["lanes"]})
    return label, "mismatch", ", ".join(ids)


def combine_checks(hosted: list[dict]) -> dict:
    event = hosted[0].get("event")
    workflow = hosted[0].get("workflow", "ci")
    lanes = {}
    scope_skips = set()
    for report in hosted:
        if report.get("event") != event:
            raise ValueError("hosted receipts disagree on the workflow event")
        if report.get("workflow", "ci") != workflow:
            raise ValueError("hosted receipts disagree on the workflow")
        if lanes.keys() & report["lanes"].keys():
            raise ValueError("hosted receipts contain duplicate check IDs")
        lanes.update(report["lanes"])
        if report.get("scope_skipped") is True:
            scope_skips.update(report["lanes"])
    return {
        "event": event,
        "workflow": workflow,
        "lanes": lanes,
        "scope_skips": scope_skips,
    }


def _required_checks(jobs: dict) -> set[str]:
    required = {
        name
        for name, job in jobs.items()
        if job.get("environment") == "ci-image" and not job["container"]
    }
    if not required:
        raise ValueError("manifest has no migrated Docker-free checks")
    return required


def _expected_skip_row(
    name: str, left: str, right: str, event: str, job: dict
) -> Row:
    expected = {"skipped"}
    if job.get("hosted_event_guard") == "job":
        expected.add("missing")
    agrees = right in expected and left in {"pass", "skipped"}
    status = "match" if agrees else "mismatch"
    return name, status, f"local {left}, hosted {right} (expected on {event})"


def _invocations_agree(
    local: dict, hosted: dict, job: dict, strict: bool, key: str | None
) -> bool:
    left, right = local.get("invocation"), hosted.get("invocation")
    if not strict and all(
        item is None or "argv" not in item for item in (left, right)
    ):
        # Retain diagnostic comparisons for pre-dispatch receipts.
        return (left is None and right is None) or (
            left == invocation(job, local=True)
            and right == invocation(job, local=False)
        )
    if not key or not isinstance(left, dict) or not isinstance(right, dict):
        return False
    for recorded, offline in ((left, True), (right, False)):
        declared = invocation(job, local=offline)
        inputs = recorded.get("inputs")
        if (
            recorded.get("argv")
            != shell_argv(declared["command"], local=offline)
            or recorded.get("suites") != declared["suites"]
            or recorded.get("environment_key") != key
            or not isinstance(inputs, dict)
            or inputs.keys() != set(DISPATCH_INPUTS)
        ):
            return False
    return left["inputs"] == right["inputs"]


def _check_row(name, local, hosted, job, *, required, strict) -> Row | None:
    left, right = outcome(local, name), outcome(hosted, name)
    event = hosted.get("event")
    if event and hosted_skip(job, event):
        return _expected_skip_row(name, left, right, event, job)
    if left == right == "pass":
        if _invocations_agree(
            local["lanes"][name],
            hosted["lanes"][name],
            job,
            strict,
            local.get("environment_key"),
        ):
            return name, "match", MATCHED_PASS
        return (
            name,
            "mismatch",
            "command arguments, test suites or environment differ",
        )
    if left == right == "skipped" and name in hosted["scope_skips"]:
        return name, "match", "local and hosted skipped by scope"
    if required or right == "skipped" or {left, right} <= RAN:
        return name, "mismatch", f"local {left}, hosted {right}"
    return None


def check_rows(
    local: dict, hosted: dict, jobs: dict, *, strict: bool = False
) -> list[Row]:
    workflow = hosted["workflow"]
    scoped = {
        name: job
        for name, job in jobs.items()
        if job.get("workflow", "ci") == workflow
    }
    required = _required_checks(scoped)
    hosted_only = {
        name
        for name, job in scoped.items()
        if job["container"] or "hosted" in job
    }
    rows = [
        (name, "mismatch", "unexpected hosted check ID")
        for name in sorted(hosted["lanes"].keys() - scoped.keys())
    ]
    for name in sorted(scoped.keys() - hosted_only):
        row = _check_row(
            name,
            local,
            hosted,
            jobs[name],
            required=name in required,
            strict=strict,
        )
        if row is not None:
            rows.append(row)
    passed = sum(row[2] == MATCHED_PASS for row in rows)
    rows.extend(hosted_only_failures(hosted, scoped, required & hosted_only))
    return [
        ("Checks passed", "match", str(passed)),
        *(
            row
            for row in rows
            if row[2] != MATCHED_PASS or row[0] == COVERAGE_LANE
        ),
        ("Hosted-only IDs", "listed", ", ".join(sorted(hosted_only))),
    ]


def merge_workflows(jobs: dict) -> dict[str, set[str]]:
    """Group receipt-producing checks expected at ready by workflow path."""
    workflows: dict[str, set[str]] = {}
    for name, job in jobs.items():
        if (
            job.get("environment") == "ci-image"
            and not job["container"]
            and not hosted_skip(job, "pull_request")
        ):
            path = f".github/workflows/{job['workflow']}.yml"
            workflows.setdefault(path, set()).add(name)
    return workflows


def run_rows(
    local: dict,
    tree: str,
    jobs: dict,
    run: dict,
    *,
    carried_on: str | None = None,
) -> list[Row]:
    """Compare receipts from the exact completed ready run attempt."""
    with TemporaryDirectory(prefix="ci-parity-", dir=TEMP_ROOT) as tmp:
        directory = Path(tmp)
        download_receipts(str(run["id"]), directory, run["run_attempt"])
        reports = hosted_receipts(directory)
    hosted = combine_checks(reports)
    if hosted["event"] != "pull_request" or (
        hosted["workflow"] != Path(run["path"]).stem
    ):
        raise ValueError("receipt does not identify the ready workflow")
    return [
        *identity_rows(
            local, reports, tree, at_merge=True, carried_on=carried_on
        ),
        *check_rows(local, hosted, jobs, strict=True),
    ]


def mismatch_names(rows: list[Row]) -> set[str]:
    return {name for name, status, _ in rows if status == "mismatch"}


def hosted_only_failures(
    hosted: dict, jobs: dict, names: set[str]
) -> list[Row]:
    rows = []
    event = hosted.get("event")
    for name in sorted(names):
        result = outcome(hosted, name)
        job = jobs[name]
        expected = {"pass"}
        if hosted_skip(job, event):
            expected = {"skipped"}
            if job.get("hosted_event_guard") == "job":
                expected.add("missing")
        if result not in expected:
            rows.append((name, "mismatch", f"hosted-only check {result}"))
    return rows


def print_table(rows: list[Row]) -> None:
    print(f"{'Item':<22} {'Parity':<9} Details")
    for name, status, detail in rows:
        prefix = f"{name:<22} {status:<9} "
        print(
            fill(
                detail,
                width=80,
                initial_indent=prefix,
                subsequent_indent=" " * len(prefix),
                break_long_words=False,
                break_on_hyphens=False,
            )
            if detail
            else prefix.rstrip()
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("local", type=Path, help="ci-dev receipt.json")
    hosted = parser.add_mutually_exclusive_group(required=True)
    hosted.add_argument("--hosted-dir", type=Path, help="extracted artifacts")
    hosted.add_argument("--run-id", help="GitHub Actions workflow run ID")
    parser.add_argument("--attempt", type=int, help="compare one run attempt")
    args = parser.parse_args(argv)
    run_id: str | None = args.run_id
    if run_id is not None and (not run_id.isascii() or not run_id.isdecimal()):
        parser.error("--run-id must be a numeric GitHub Actions run ID")
    if args.attempt is not None and (run_id is None or args.attempt < 1):
        parser.error(
            "--attempt requires --run-id and a positive attempt number"
        )
    try:
        local = load_receipt(args.local)
        tree, jobs = source(local["commit"])
        if run_id is not None:
            with TemporaryDirectory(prefix="ci-parity-", dir=TEMP_ROOT) as tmp:
                download_receipts(run_id, Path(tmp), args.attempt)
                reports = hosted_receipts(Path(tmp))
        else:
            reports = hosted_receipts(args.hosted_dir)
        rows = identity_rows(local, reports, tree)
        rows.extend(check_rows(local, combine_checks(reports), jobs))
    except (OSError, ValueError) as error:
        rows = [("Input", "mismatch", str(error))]
    print_table(rows)
    return int(any(status == "mismatch" for _, status, _ in rows))


if __name__ == "__main__":
    sys.exit(main())
