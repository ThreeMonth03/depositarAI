"""Reject growth of the basedpyright baseline relative to the CI base."""

import json
import re
import subprocess
import sys
from pathlib import Path

BASELINE = ".basedpyright/baseline.json"


def count(baseline: bytes) -> int:
    return sum(len(items) for items in json.loads(baseline)["files"].values())


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", "--no-replace-objects", *args])


def main() -> None:
    base = sys.argv[1]
    if re.fullmatch(r"[0-9a-f]{40}", base) is None:
        raise SystemExit("Invalid type-check base SHA.")
    git("cat-file", "-e", f"{base}^{{commit}}")
    if git("ls-tree", base, "--", BASELINE):
        previous = count(git("show", f"{base}:{BASELINE}"))
        current = count(Path(BASELINE).read_bytes())
        if current > previous:
            raise SystemExit(
                f"Type baseline grew from {previous} to {current}."
            )


if __name__ == "__main__":
    main()
