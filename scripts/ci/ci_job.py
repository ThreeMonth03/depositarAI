"""Run a named CI job from the checkout's manifest."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import TextIO, cast

import tomllib

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.ci.ci_invocation import record_invocation
from scripts.ci.ci_test_counts import COUNTS_PREFIX

MANIFEST = Path("scripts/ci/jobs.toml")
TEST_RUNNERS = ("pytest", "unittest", "node", "playwright")
COUNT_FIELDS = ("selected", "executed", "skipped")
PROOF = re.compile(
    rf"CI_TEST_PROOF ({'|'.join(TEST_RUNNERS)}) ([a-z0-9-]+)"
    r" (\d+) (\d+) (\d+) (\d+)"
)


def manifest(checkout: Path) -> dict:
    """Read the job entries from a source checkout."""
    with (checkout / MANIFEST).open("rb") as stream:
        return tomllib.load(stream)["jobs"]


def prepare_environment(job: dict, *, local: bool) -> None:
    prefix = os.environ.get("CI_ENV")
    if not prefix:
        return
    if not local and job.get("environment") == "ci-image":
        if "CI_VENV" not in os.environ:
            venv = Path(prefix) / job.get("profile", "checkout")
            os.environ["CI_VENV"] = str(venv)
            os.environ["PATH"] = f"{venv / 'bin'}:{os.environ['PATH']}"
        os.environ["UV_OFFLINE"] = "1"
    if job.get("prepare") == "web":
        modules = Path("web/node_modules")
        if modules.is_dir():
            return
        shutil.copytree(
            Path(prefix) / "npm/web/node_modules", modules, symlinks=True
        )
        modules.chmod(modules.stat().st_mode | 0o200)


def count_errors(key: str, counts: list[int]) -> Iterable[str]:
    selected, executed, skipped, reasonless = counts
    if not selected:
        yield f"{key} selected zero tests"
    if executed + skipped != selected:
        yield f"{key} executed plus skipped differs from selected"
    if reasonless:
        yield f"{key} reported {reasonless} skips without a reason"


def count_tests(
    lines: Iterable[str], suites: list[str]
) -> tuple[dict, list[str]]:
    """Validate runner records and total their counts by runner."""
    totals = {}
    seen = set()
    errors = []
    for line in lines:
        if not line.startswith("CI_TEST_PROOF "):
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
        for field, count in zip(total, values[:3], strict=True):
            total[field] += count
    errors.extend(f"missing suite {key}" for key in sorted(set(suites) - seen))
    return totals, errors


def output_lines(output: Iterable[str]) -> Iterable[str]:
    for line in output:
        print(line, end="", flush=True)
        yield line


def run_job(argv: list[str], suites: list[str]) -> int:
    with subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    ) as process:
        output = cast(TextIO, process.stdout)
        totals, errors = count_tests(output_lines(output), suites)
        status = process.wait()
    if suites or totals:
        print(COUNTS_PREFIX + json.dumps(totals, sort_keys=True), flush=True)
    for error in errors:
        print(f"test execution proof: {error}", file=sys.stderr)
    if errors:
        print(
            "Fix: restore the declared test commands and their proof options, "
            "check test selection, and give every skip a reason.",
            file=sys.stderr,
        )
    return status or int(bool(errors))


def invocation(job: dict, *, local: bool) -> dict:
    """Describe the command and test suites selected by the dispatcher."""
    entry = job.get("local", job) if local else job
    return {
        "command": entry.get("command"),
        "suites": entry.get("suites", job.get("suites", [])),
    }


def shell_argv(command: str, *, local: bool) -> list[str]:
    shell = ["bash", "-eo", "pipefail"] if local else ["bash", "-e"]
    return [*shell, "-c", command]


def run(args: argparse.Namespace) -> int:
    jobs = manifest(Path(__file__).resolve().parents[2])
    if args.id not in jobs:
        raise ValueError(f"unknown CI job ID {args.id!r}")
    job = jobs[args.id]
    selected = invocation(job, local=args.local)
    command = selected["command"]
    if not isinstance(command, str) or not command.strip():
        raise ValueError(f"CI job {args.id!r} has no command")
    prepare_environment(job, local=args.local)
    print(f"{args.id}: {command}", flush=True)
    suites = selected["suites"]
    argv = shell_argv(command, local=args.local)
    if args.local or job.get("environment") == "ci-image":
        record_invocation(args.id, argv, suites)
    if suites:
        return run_job(argv, suites)
    return os.execvp(argv[0], argv)


def main() -> int:
    if sys.argv[1:] == ["--manifest"]:
        print(json.dumps(manifest(Path.cwd())))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--local", action="store_true", help="use ci-dev inputs"
    )
    parser.add_argument("id")
    args = parser.parse_args()
    try:
        return run(args)
    except (OSError, ValueError) as error:
        print(f"ci.sh: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
