"""Validate and select the locked Python lint tools."""

import re
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path


def check_policy(lock, mode):
    local_tools = {"ruff", "vulture"}
    ci_tools = {
        "import-linter",
        "click",
        "grimp",
        "rich",
        "markdown-it-py",
        "mdurl",
        "pygments",
        "shellcheck-py",
        "yamllint",
        "pathspec",
        "pyyaml",
    }
    required = local_tools | ci_tools if mode == "install-ci" else local_tools
    selected = {}
    for line in lock.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([a-z0-9-]+)==([^ ;]+)", line)
        if match is None:
            continue
        name, pinned = match.groups()
        if name not in required and name != "tomli":
            continue
        if name in selected or not re.search(
            r" --hash=sha256:[0-9a-f]{64}$", line
        ):
            raise SystemExit("Invalid lint tool requirements lock.")
        selected[name] = (pinned, line)
    if not required <= selected.keys():
        raise SystemExit("Lint tool pins are missing from the existing lock.")
    if mode.startswith("install"):
        if sys.prefix == sys.base_prefix:
            raise SystemExit(
                "Activate a Python virtual environment before install."
            )
        print("\n".join(line for _, line in selected.values()))
    else:
        try:
            matched = all(
                version(name) == selected[name][0] for name in local_tools
            )
        except PackageNotFoundError:
            matched = False
        if not matched:
            raise SystemExit(
                "Install the locked lint tools before running checks."
            )


if __name__ == "__main__":
    check_policy(Path(sys.argv[1]), sys.argv[2])
