"""Run one check of scripts/ci/jobs.toml with the programs of this machine.

make ci-dev LANES=NAME runs it with the programs of CI, unless only GitHub can.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from collections import deque
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path
from typing import TextIO, cast

from scripts.ci.runner.failure import TAIL_SIZE, clean, failure

try:
    import tomllib
except ModuleNotFoundError:
    sys.exit("This command needs Python 3.11 or newer as python3.")

MANIFEST = Path("scripts/ci/jobs.toml")
OFFLINE = (sys.executable, "-B", "-m", "scripts.ci.runner.offline")
COUNTS_PREFIX = "CI_TEST_COUNTS "
TEST_RUNNERS = ("pytest", "unittest", "node", "playwright")
COUNT_FIELDS = ("selected", "executed", "skipped")
PROOF = re.compile(
    rf"CI_TEST_PROOF ({'|'.join(TEST_RUNNERS)}) ([\w.-]+)"
    r" (\d+) (\d+) (\d+)"
)


def manifest(checkout: Path, section: str = "jobs") -> dict:
    """Read one section of the manifest from a source checkout."""
    with (checkout / MANIFEST).open("rb") as stream:
        return tomllib.load(stream)[section]


def use_packages(job: dict) -> None:
    """Put the Python packages of a job first, if they match the lock."""
    directory = os.environ.get("CI_ENV")
    if not directory:
        return
    name = job.get("packages", "checks")
    installer = "scripts/ci/install/packages.sh"
    subprocess.run(["bash", installer, "--check", directory, name], check=True)
    os.environ["PATH"] = f"{directory}/{name}/bin:{os.environ['PATH']}"
    if not job["container"]:
        os.environ["UV_OFFLINE"] = "1"


def count_errors(key: str, counts: list[int]) -> Iterable[str]:
    selected, executed, skipped = counts
    if not selected:
        yield f"{key} selected zero tests"
    if executed + skipped != selected:
        yield f"{key} executed plus skipped differs from selected"
    if skipped:
        yield f"{key} skipped {skipped} tests"


def count_tests(
    lines: Iterable[str], suites: list[str]
) -> tuple[dict, list[str]]:
    """Validate runner records and total their counts by runner."""
    totals = {}
    seen = set()
    errors = []
    for line in lines:
        if not suites or not line.startswith("CI_TEST_PROOF "):
            continue
        match = PROOF.fullmatch(line.rstrip())
        if match is None:
            errors.append("malformed runner record")
            continue
        runner, suite, *counts = match.groups()
        key = f"{runner}/{suite}"
        if key not in suites or key in seen:
            errors.append(f"unexpected or duplicate suite {key}")
            continue
        seen.add(key)
        values = list(map(int, counts))
        errors.extend(count_errors(key, values))
        total = totals.setdefault(runner, dict.fromkeys(COUNT_FIELDS, 0))
        for field, count in zip(total, values, strict=True):
            total[field] += count
    errors.extend(f"missing suite {key}" for key in sorted(set(suites) - seen))
    return totals, errors


def output_lines(output: Iterable[str], tail: deque[str]) -> Iterable[str]:
    for line in output:
        print(line, end="", flush=True)
        if useful := clean(line):
            tail.append(useful)
        yield line


def run_job(argv: list[str], suites: list[str], lane: str = "") -> int:
    tail: deque[str] = deque(maxlen=TAIL_SIZE)
    with subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    ) as process:
        output = cast(TextIO, process.stdout)
        totals, errors = count_tests(output_lines(output, tail), suites)
        status = process.wait()
    if suites or totals:
        print(COUNTS_PREFIX + json.dumps(totals, sort_keys=True), flush=True)
    for error in errors:
        message = f"test execution proof: {error}"
        print(message, file=sys.stderr)
        tail.append(clean(message))
    if errors:
        print(
            "Fix: run every selected test. Give a skipped test what it needs, "
            "or delete it. Restore a missing test command.",
            file=sys.stderr,
        )
    status = status or int(bool(errors))
    if status and lane and (summary := os.environ.get("GITHUB_STEP_SUMMARY")):
        with suppress(OSError), Path(summary).open("a") as out:
            out.write(failure(lane, tail))
    return status


def run(args: argparse.Namespace) -> int:
    jobs = manifest(Path.cwd())
    if args.id not in jobs:
        raise ValueError(f"unknown CI job ID {args.id!r}")
    job = jobs[args.id]
    entry = job.get("local", job) if args.local else job
    command = entry.get("command")
    if not isinstance(command, str) or not command.strip():
        raise ValueError(f"CI job {args.id!r} has no command")
    use_packages(job)
    print(f"{args.id}: {command}", flush=True)
    argv = ["bash", "-eo", "pipefail", "-c", command]
    if job.get("offline"):
        argv = [*OFFLINE, *argv]
    suites = job.get("suites", [])
    if suites or os.environ.get("GITHUB_STEP_SUMMARY"):
        return run_job(argv, suites, args.id)
    return os.execvp(argv[0], argv)


def main() -> int:
    if sys.argv[1:] == ["--manifest"]:
        print(json.dumps(manifest(Path.cwd())))
        return 0
    parser = argparse.ArgumentParser(prog="ci.sh", description=__doc__)
    parser.add_argument(
        "--local", action="store_true", help="use ci-dev inputs"
    )
    parser.add_argument("id", help="the name of a check in that file")
    args = parser.parse_args()
    try:
        return run(args)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"ci.sh: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
