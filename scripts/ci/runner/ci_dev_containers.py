"""Prepare the checks of `make ci-dev` that need Docker."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from scripts.ci.runner.ci_image import SOCKET

EXPRESSION = re.compile(r"\$\{\{ (.+?) \}\}")


def owner(check: dict) -> str:
    """Name what the checks of one hosted job work on."""
    return check["image"]["name"] if "image" in check else check["id"]


def workspace(scratch: Path, check: dict) -> Path:
    """Create RUNNER_TEMP for the checks that hand files to each other."""
    website = check.get("scope") == "website"
    path = scratch / f"temp-{'website' if website else owner(check)}"
    path.mkdir(exist_ok=True)
    return path


def hosted_values(check: dict, temp: Path, revision: dict) -> dict[str, str]:
    """Replace the GitHub expressions in the variables of the hosted step."""
    outputs = temp / "outputs"
    lines = outputs.read_text().splitlines() if outputs.exists() else []
    produced = dict(line.split("=", 1) for line in lines)
    pull_request = revision["event"] == "pull_request"
    known = {
        "runner.temp": str(temp),
        "github.event.pull_request.base.sha": (
            revision["base"] if pull_request else ""
        ),
    }

    def value(match: re.Match) -> str:
        name = match[1]
        source, _, field = name.rpartition(".")
        if name in known:
            return known[name]
        # GitHub reads a missing matrix field or step output as empty.
        if source == "matrix" and "image" in check:
            return str(check["image"].get(field, ""))
        if source.endswith(".outputs"):
            return produced.get(field, "")
        raise ValueError(f"no local value for {name}")

    if check["hosted_env"] is None:
        raise ValueError(f"the workflow has no step {check['step']!r}")
    return {
        name: EXPRESSION.sub(value, str(text))
        for name, text in check["hosted_env"].items()
        # The lane name selects the suite. A local run has its own packages,
        # and collects coverage only for its own report.
        if name not in {"SUITE", "CI_COVERAGE", "CI_ENV"}
    }


def prepare(
    check: dict, checkout: Path, scratch: Path, temporary: Path, revision: dict
) -> tuple[Path, Path | None, dict[str, str]]:
    """Return a check's checkout, Docker socket and extra variables."""
    if not check.get("container"):
        return checkout, None, {}
    # The checks of one image share a checkout. Other checks change theirs.
    source = scratch / f"source-{owner(check)}"
    if not source.exists():
        clone = ["git", "clone", "--quiet", "--template="]
        subprocess.run([*clone, str(checkout), str(source)], check=True)
    temp = workspace(scratch, check)
    return (
        source,
        SOCKET,
        {
            # Docker mounts these paths, so they must exist on the host.
            "HOME": str(temporary / "home"),
            "TMPDIR": str(temporary),
            "RUNNER_TEMP": str(temp),
            "GITHUB_OUTPUT": str(temp / "outputs"),
            "GITHUB_REPOSITORY": "ThreeMonth03/depositarAI",
            "GITHUB_SHA": revision["commit"],
            "GITHUB_RUN_ID": scratch.name,
            "GITHUB_RUN_ATTEMPT": "1",
            "BUILDX_CONFIG": str(temp / "buildx"),
            # Builds and tests may download pinned files, as on GitHub.
            "UV_OFFLINE": "0",
            **hosted_values(check, temp, revision),
        },
    )
