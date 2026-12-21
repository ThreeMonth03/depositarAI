"""Record Python profile selections and configured skips from a checkout."""

import argparse
import csv
import re
import shlex
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest import TestCase

import pytest
import tomllib
from _pytest.mark import MarkMatcher
from _pytest.mark.expression import Expression
from _pytest.skipping import evaluate_skip_marks, evaluate_xfail_marks

# Include direct unittest invocations that do not go through the pytest runner.
UNITTEST_RUNNERS = (
    "Makefile",
    "scripts/ci/select-scan-images.sh",
    "scripts/ci/observability-fixtures.sh",
    "scripts/ci/verify-api-images.sh",
    "scripts/test-search-api.sh",
    "scripts/ci/web-sessions.sh",
)
PUBLIC_ENTRY_JOBS = {
    "private-website-oss-policy": "oss-policy-anubis",
    "private-website-oss-policy-native": "oss-policy-native",
    "private-website-oss-policy-runtime": "oss-policy-runtime",
    "private-website-oss-gateway": "oss-gateway-a",
    "private-website-oss-gateway-b": "oss-gateway-b",
}


def pytest_selection(lane, detail=""):
    raw = subprocess.check_output(
        [
            "bash",
            "-ec",
            'source scripts/ci/run-pytest.sh; pytest_selection "$1" "$2";'
            ' printf "%s\\0" "${pytest_args[@]}"',
            "--",
            "--" + lane,
            detail,
        ],
        text=True,
        timeout=20,
    )
    args = raw.removesuffix("\0").split("\0")
    mark = args.index("-m")
    roots = tuple(Path(arg) for arg in args[:mark] if not arg.startswith("-"))
    for root in roots:
        if not root.exists():
            raise ValueError(f"{lane}: {root} does not exist")
    ignored = {
        Path(arg.removeprefix("--ignore="))
        for arg in args
        if arg.startswith("--ignore=")
    }
    return Expression.compile(args[mark + 1]), roots, ignored


def pytest_profiles():
    from conftest import PATH_SELECTED_LANES, PYTEST_PROFILES

    profiles = {lane: pytest_selection(lane) for lane in PATH_SELECTED_LANES}
    documented = dict(PYTEST_PROFILES)
    for profile, mark in (
        ("host-core", documented["integration/core"]),
        ("performance", documented["performance"]),
        ("all", "unit or integration or image or web"),
    ):
        profiles[profile] = Expression.compile(mark), (), set()
    for name in ("runtime-offline", "runtime-docker"):
        profiles[name] = pytest_selection("host-runtime", name)
    for profile, mark in PYTEST_PROFILES:
        if profile.startswith("web/oss-"):
            name = profile.removeprefix("web/")
            profiles[name] = pytest_selection("web-public-entry", mark)
    return profiles


def unittest_profiles():
    profiles = {}
    for filename in UNITTEST_RUNNERS:
        source = Path(filename).read_text().replace("\\\n", " ")
        for name, command in re.findall(
            r"unittest_proof(?:\.py)? ([\w-]+) ([^\n]+)", source
        ):
            profiles[name] = tuple(
                arg
                for arg in shlex.split(command)
                if arg.startswith(("tests.", "search.tests."))
            )
    return profiles


def pytest_items(items, selection):
    expression, roots, ignored = selection
    for item in items:
        path = Path(item.nodeid.split("::", 1)[0])
        if (
            path not in ignored
            and (not roots or any(path.is_relative_to(root) for root in roots))
            and expression.evaluate(
                MarkMatcher.from_markers(item.iter_markers())
            )
        ):
            yield item


def unittest_items(items, selectors):
    for item in items:
        cls = getattr(item, "cls", None)
        if cls is not None and issubclass(cls, TestCase):
            path = item.nodeid.split("::", 1)[0]
            module = path.removesuffix(".py").replace("/", ".")
            name = f"{module}.{cls.__qualname__}.{item.name}"
            if any(
                name == selector or name.startswith(selector + ".")
                for selector in selectors
            ):
                yield item


def configured_skip(item, profile):
    if profile == "host-core" and item.get_closest_marker("image_dependency"):
        return True
    xfail = evaluate_xfail_marks(item)
    return bool(
        (xfail and not xfail.run)
        or evaluate_skip_marks(item)
        or getattr(getattr(item, "cls", None), "__unittest_skip__", False)
        or getattr(getattr(item, "obj", None), "__unittest_skip__", False)
    )


def job_profiles() -> Iterator[tuple[str, str, str]]:
    jobs = tomllib.loads(Path("scripts/ci/jobs.toml").read_text())["jobs"]
    for job, data in sorted(jobs.items()):
        suites = {
            *data.get("suites", []),
            *data.get("local", {}).get("suites", []),
        }
        for suite in sorted(suites):
            framework, profile = suite.split("/")
            if framework in {"pytest", "unittest"}:
                yield framework, job, profile


def record_rows(items):
    pytest_lanes, unittest_lanes = pytest_profiles(), unittest_profiles()
    used_lanes = set()
    for framework, job, profile in job_profiles():
        if framework == "pytest":
            lane = PUBLIC_ENTRY_JOBS.get(job, profile)
            selected = pytest_items(items, pytest_lanes[lane])
            used_lanes.add(lane)
        else:
            selected = unittest_items(items, unittest_lanes[profile])
        yield from profile_rows(selected, framework, job, profile)
    for lane in sorted(pytest_lanes.keys() - used_lanes):
        selected = pytest_items(items, pytest_lanes[lane])
        yield from profile_rows(selected, "pytest", "profile-runner", lane)


def profile_rows(items, framework, job, profile):
    selected = list(items)
    if not selected:
        raise ValueError(f"{job}/{profile}: no collected tests")
    for item in selected:
        outcome = "skipped" if configured_skip(item, profile) else "selected"
        yield framework, job, profile, outcome, item.nodeid


class Inventory:
    def __init__(self, output, run_id):
        self.output = output
        self.run_id = run_id

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session):
        if session.exitstatus != pytest.ExitCode.OK:
            return
        try:
            records = list(record_rows(session.items))
        except (KeyError, ValueError, subprocess.SubprocessError) as error:
            raise pytest.UsageError(str(error)) from error
        with self.output.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
            writer.writerow(("run_id", self.run_id))
            writer.writerow(("tier", "job", "profile", "status", "test_id"))
            writer.writerows(records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--run-id", required=True)
    args = parser.parse_args()
    args.output.unlink(missing_ok=True)
    # This file can run by absolute path from a checkout predating the move.
    sys.path.insert(0, str(Path.cwd()))
    return pytest.main(
        ["--collect-only", "--check-test-tiers", "-p", "no:terminal"],
        plugins=[Inventory(args.output, args.run_id)],
    )


if __name__ == "__main__":
    raise SystemExit(main())
