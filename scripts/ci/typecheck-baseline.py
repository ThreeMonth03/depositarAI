"""Reject growth and retained debt in the basedpyright baseline."""

import argparse
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.ci.baseline_git import changed_paths, git, merge_base

BASELINE = ".basedpyright/baseline.json"


def read_baseline(data: bytes) -> dict[str, Counter[str]]:
    files = {}
    for name, rows in json.loads(data)["files"].items():
        path = name.removeprefix("./")
        if path in files or not isinstance(rows, list):
            raise ValueError("Expected a single list of entries per file.")
        # Compare complete entries and preserve duplicates.
        files[path] = Counter(json.dumps(row, sort_keys=True) for row in rows)
    return files


def check(repo: Path, ref: str) -> int:
    base = merge_base(repo, ref)
    previous = {}
    if git(repo, "ls-tree", base, "--", BASELINE):
        previous = read_baseline(git(repo, "show", f"{base}:{BASELINE}"))
    current = read_baseline((repo / BASELINE).read_bytes())
    changed = changed_paths(repo, base)
    failed = False
    for path, entries in sorted(current.items()):
        inherited = previous.get(path, Counter())
        remaining = sum(entries.values())
        added = sum((entries - inherited).values())
        if path in changed and inherited and remaining:
            print(
                f"{path!r}: clear {remaining} remaining type-baseline entries "
                "in this changed file.",
                file=sys.stderr,
            )
            failed = True
        if added:
            print(
                f"{path!r}: {added} added type-baseline entries "
                f"({remaining} remaining). The baseline is shrink-only.",
                file=sys.stderr,
            )
            failed = True
    return int(failed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="ref to compare with HEAD")
    # static-check.sh also calls this script with a positional base SHA.
    parser.add_argument("base_sha", nargs="?", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        return check(Path.cwd(), args.base or args.base_sha or "origin/main")
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        subprocess.SubprocessError,
    ):
        print(
            "Cannot check the type baseline. Run from the repository root "
            "with a valid baseline and the base commit available.",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
