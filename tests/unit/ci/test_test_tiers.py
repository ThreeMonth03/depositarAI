"""Check collection against the dependencies of the API test image."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci.image_python_lock import BAKE, lock_packages
from search.operations import dockerfile

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]


def stage_commands(source: str, target: str):
    stages = {stage.alias: stage for stage in dockerfile.from_stages(source)}
    assert target in stages, f"Dockerfile has no {target} stage"
    selected = set()
    while target in stages:
        stage = stages[target]
        assert stage.line not in selected, f"Cyclic Docker stage {target}"
        selected.add(stage.line)
        target = stage.image.lower()

    stage_line = 0
    for row in dockerfile.instructions(source):
        if row.command == "FROM":
            stage_line = row.number
        elif row.command == "RUN" and stage_line in selected:
            yield row.arguments


def image_packages(recipe: dict) -> set[str]:
    path = ROOT / recipe["dockerfile"]
    commands = "\n".join(stage_commands(path.read_text(), recipe["target"]))
    exports = {
        lock: tuple(re.findall(r"--only-group\s+(\S+)", flags))
        for flags, lock in re.findall(
            r"\buv export ([^&\n]+?)\s+-o\s+(\S+)", commands
        )
    }
    installed = set(
        re.findall(r"\bpip install\b[^&\n]*?\s-r\s+(\S+)", commands)
    )
    assert installed and all(exports.get(lock) for lock in installed), (
        f"Expected group lock exports for {recipe['dockerfile']} installs"
    )
    return {
        package
        for lock in installed
        for package in lock_packages(exports[lock], None)
    }


def web_only_packages() -> list[str]:
    targets = json.loads((ROOT / BAKE).read_text())["target"]
    return sorted(
        image_packages(targets["web"]) - image_packages(targets["api-tests"])
    )


def pytest_arguments(lane: str) -> list[str]:
    output = subprocess.check_output(
        [
            "bash",
            "-ec",
            'source scripts/ci/run-pytest.sh; pytest_selection "$1"\n'
            'printf "%s\\0" "${pytest_args[@]}"',
            "--",
            lane,
        ],
        cwd=ROOT,
        text=True,
    )
    return output.removesuffix("\0").split("\0")


def test_api_lanes_collect_without_web_packages():
    blocked = ",".join(web_only_packages())
    # Pytest imports files before conftest assigns tiers and -m filters items.
    for lane in ("--api-checkout", "--search-image"):
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "tests.support.collect_without_web",
                blocked,
                "--collect-only",
                "--tb=short",
                "-qq",
                *pytest_arguments(lane),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == 0, (
            f"{lane} collection with web-only packages blocked ({blocked})\n"
            f"{result.stdout}{result.stderr}"
        )
