"""Validate and select the locked Python lint tools."""

import re
import sys
from importlib.metadata import PackageNotFoundError, version


CI_TOOLS = {
    "import-linter",
    "click",
    "grimp",
    "rich",
    "markdown-it-py",
    "mdurl",
    "pygments",
    "setuptools",
    "shellcheck-py",
    "yamllint",
    "zizmor",
    "pathspec",
    "pyyaml",
}


def select_pins(requirements, required, *, optional=()):
    selected = {}
    joined = re.sub(r"\\\n[ \t]+", "", requirements)
    for line in joined.splitlines():
        match = re.match(r"^([a-z0-9-]+)==([^ ;]+)", line)
        if match is None:
            continue
        name, pinned = match.groups()
        if name not in required and name not in optional:
            continue
        if name in selected or not re.search(
            r" --hash=sha256:[0-9a-f]{64}$", line
        ):
            raise SystemExit("Invalid lint tool requirements lock.")
        selected[name] = (pinned, line)
    if not required <= selected.keys():
        raise SystemExit("Lint tool pins are missing from the existing lock.")
    return selected


def check_policy(requirements, mode):
    required = {"ruff", "vulture"}
    if mode == "install-ci":
        required |= CI_TOOLS
    selected = select_pins(requirements, required, optional={"tomli"})

    if mode.startswith("install"):
        if sys.prefix == sys.base_prefix:
            raise SystemExit(
                "Activate a Python virtual environment before install."
            )
        print("\n".join(line for _, line in selected.values()))
    else:
        try:
            matched = all(
                version(name) == selected[name][0] for name in required
            )
        except PackageNotFoundError:
            matched = False
        if not matched:
            raise SystemExit(
                "Install the locked lint tools before running checks."
            )


if __name__ == "__main__":
    check_policy(sys.stdin.read(), sys.argv[1])
