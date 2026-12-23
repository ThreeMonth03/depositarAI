"""Check that the active Python lint tools match the lock."""

import re
import subprocess
import sys
import sysconfig
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

REQUIRED = {"complexipy", "ruff", "vulture"}
MISMATCH = (
    "These Python lint tools do not match dependencies/uv.lock. To check a "
    "commit, run make ci-dev LANES=lint. To format files, run make format. "
    "For the commit hook, update the Python environment described in "
    "docs/guide/development.md."
)


def locked_versions(requirements):
    selected = {}
    joined = re.sub(r"\\\n[ \t]+", "", requirements)
    for line in joined.splitlines():
        match = re.match(r"^([a-z0-9-]+)==([^ ;]+)", line)
        if match is None:
            continue
        name, pinned = match.groups()
        if name not in REQUIRED:
            continue
        if name in selected or not re.search(
            r" --hash=sha256:[0-9a-f]{64}$", line
        ):
            raise SystemExit("Invalid lint tool requirements lock.")
        selected[name] = pinned
    if REQUIRED - selected.keys():
        raise SystemExit("Lint tool pins are missing from the existing lock.")
    return selected


def installed_ruff(pinned):
    ruff = Path(sysconfig.get_path("scripts")) / "ruff"
    try:
        reported = subprocess.check_output([ruff, "--version"], text=True)
    except (OSError, subprocess.CalledProcessError):
        reported = ""
    return ruff if reported.split()[:2] == ["ruff", pinned] else None


def locked_ruff(requirements):
    """Return the Ruff binary once every lint tool matches the lock."""
    pins = locked_versions(requirements)
    try:
        matched = all(version(name) == pins[name] for name in REQUIRED)
    except PackageNotFoundError:
        matched = False
    ruff = installed_ruff(pins["ruff"])
    if not matched or ruff is None:
        raise SystemExit(MISMATCH)
    return ruff


if __name__ == "__main__":
    print(locked_ruff(sys.stdin.read()))
