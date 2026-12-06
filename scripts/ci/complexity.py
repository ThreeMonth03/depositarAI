"""Fail on any C901 finding in the product and keep Ruff's native report."""

import argparse
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
PRODUCT_PATHS = ("search", "scripts", "tests", "deploy/docker")


class ComplexityError(ValueError):
    """The complexity report did not come from a successful Ruff check."""


def run_ruff(command):
    return subprocess.run(
        [
            *command,
            "check",
            "--no-cache",
            "--select",
            "C901",
            "--output-format",
            "json",
            *PRODUCT_PATHS,
        ],
        cwd=ROOT,
        capture_output=True,
        timeout=120,
        check=False,
    )


def report_findings(command, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(b"")
    result = run_ruff(command)
    destination.write_bytes(result.stdout)
    if result.returncode not in (0, 1):
        raise ComplexityError("Ruff could not produce the complexity report")
    try:
        findings = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        raise ComplexityError(
            "Ruff returned invalid complexity JSON"
        ) from None
    if type(findings) is not list or any(
        type(row) is not dict or row.get("code") != "C901" for row in findings
    ):
        raise ComplexityError("Ruff returned an invalid complexity report")
    if bool(findings) != (result.returncode == 1):
        raise ComplexityError("Ruff report disagrees with its exit status")
    return findings


def relative(row):
    name = Path(str(row.get("filename")))
    if name.is_absolute() and name.is_relative_to(ROOT):
        name = name.relative_to(ROOT)
    return name.as_posix()


def describe(row):
    """One Ruff-style line, relative to the repository when possible."""
    name = relative(row)
    location = row.get("location")
    if type(location) is not dict:
        location = {}
    return (
        f"{name}:{location.get('row')}:{location.get('column')}: "
        f"C901 {row.get('message')}"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument(
        "--ruff", help="explicit Ruff executable; default: this Python's Ruff"
    )
    options = parser.parse_args(argv)
    command = (
        [options.ruff]
        if options.ruff is not None
        else [sys.executable, "-I", "-B", "-m", "ruff"]
    )
    try:
        findings = report_findings(command, options.report)
    except (ComplexityError, OSError, subprocess.TimeoutExpired) as error:
        print(f"Complexity check failed: {error}", file=sys.stderr)
        return 2
    for row in findings:
        print(describe(row))
    print(f"C901: {len(findings)} findings.", flush=True)
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
