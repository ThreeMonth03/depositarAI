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
from scripts.ci.ci_image_dev import TEMP_ROOT, git
from scripts.ci.ci_image_receipt import (
    RAN,
    load_receipt,
    outcome,
    validate_receipt,
)
from scripts.ci.ci_job import MANIFEST

IDENTITIES = {
    "commit": "Commit",
    "image_tag": "Image key",
    "environment_key": "Environment key",
    "lock_digests": "Lock digests",
}

Row = tuple[str, str, str]


def download_receipts(run_id: str, directory: Path) -> None:
    """Download only receipt artifacts from the specified workflow run."""
    try:
        subprocess.run(
            [
                "gh",
                "run",
                "download",
                run_id,
                "--pattern",
                "ci-receipt-*",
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


def source(commit: str, *, read_git=None) -> tuple[str, dict]:
    if read_git is None:
        read_git = partial(git, ROOT)
    try:
        if read_git("rev-parse", "--verify", f"{commit}^{{commit}}") != commit:
            raise ValueError("receipt commit does not name a Git commit")
        tree = read_git("rev-parse", f"{commit}^{{tree}}")
        jobs = tomllib.loads(read_git("show", f"{commit}:{MANIFEST}"))["jobs"]
    except subprocess.CalledProcessError as error:
        raise ValueError("receipt commit or manifest unavailable") from error
    return tree, jobs


def identity_rows(local: dict, hosted: list[dict], tree: str) -> list[Row]:
    rows = []
    for number, report in enumerate([local, *hosted]):
        try:
            validate_receipt(report, tree=tree, allow_failures=True)
        except ValueError as error:
            side = f"Hosted {number}" if number else "Local"
            rows.append((f"{side} tree", "mismatch", str(error)))
    if not rows:
        rows.append(("Tree", "match", "Clean source tree"))
    for field, label in IDENTITIES.items():
        matches = all(report[field] == local[field] for report in hosted)
        rows.append((label, "match" if matches else "mismatch", ""))
    return rows


def combine_checks(hosted: list[dict]) -> dict:
    lanes = {}
    for report in hosted:
        if lanes.keys() & report["lanes"].keys():
            raise ValueError("hosted receipts contain duplicate check IDs")
        lanes.update(report["lanes"])
    return {"lanes": lanes}


def _required_checks(jobs: dict) -> set[str]:
    required = {
        name
        for name, job in jobs.items()
        if job.get("environment") == "ci-image" and not job["container"]
    }
    if not required:
        raise ValueError("manifest has no migrated Docker-free checks")
    return required


def check_rows(local: dict, hosted: dict, jobs: dict) -> list[Row]:
    required = _required_checks(jobs)
    hosted_only = {
        name
        for name, job in jobs.items()
        if job["container"] or "hosted" in job
    }
    rows = []
    passed = 0
    for name in sorted(jobs.keys() - hosted_only):
        left, right = outcome(local, name), outcome(hosted, name)
        if name not in required and not (left in RAN and right in RAN):
            continue
        if left == right == "pass":
            passed += 1
            continue
        status = "match" if left == right == "fail" else "mismatch"
        rows.append((name, status, f"local {left}, hosted {right}"))
    return [
        ("Checks passed", "match", str(passed)),
        *rows,
        ("Hosted-only IDs", "listed", ", ".join(sorted(hosted_only))),
    ]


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
    args = parser.parse_args(argv)
    run_id: str | None = args.run_id
    if run_id is not None and (not run_id.isascii() or not run_id.isdecimal()):
        parser.error("--run-id must be a numeric GitHub Actions run ID")
    try:
        local = load_receipt(args.local)
        tree, jobs = source(local["commit"])
        if run_id is not None:
            with TemporaryDirectory(prefix="ci-parity-", dir=TEMP_ROOT) as tmp:
                download_receipts(run_id, Path(tmp))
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
