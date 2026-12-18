"""Report PR changes to catalog recipe inputs in the GitHub job summary."""

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

RECIPE = "search/operations/catalog/backend.py"
GROUPS = {"STAGED_FILES", "BUILD_FILES", "DATA_FILES"}
SHA = re.compile(r"[0-9a-f]{40}")
PATH = re.compile(r"[a-zA-Z0-9_./-]+")


def git(*args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", *args],
        stderr=subprocess.PIPE,
        timeout=10,
    )


def recipe_paths(raw):
    groups = {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in ast.parse(raw).body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id in GROUPS
    }
    if groups.keys() != GROUPS:
        raise ValueError("catalog recipe groups are missing")
    paths = {path for group in groups.values() for path in group}
    if any(PATH.fullmatch(path) is None for path in paths):
        raise ValueError("catalog recipe path is invalid")
    return paths


def changed_recipe_paths(base, head):
    if not SHA.fullmatch(base) or not SHA.fullmatch(head):
        raise ValueError("invalid CI commit")
    paths = recipe_paths(git("show", f"{base}:{RECIPE}"))
    paths.update(recipe_paths(git("show", f"{head}:{RECIPE}")))
    diff = git("diff", "--no-renames", "--name-only", "-z", base, head, "--")
    changed = set(diff.split(b"\0"))
    return sorted(path for path in paths if path.encode("ascii") in changed)


def main():
    if sys.argv[1:] == ["--paths"]:
        print(json.dumps(sorted(recipe_paths(Path(RECIPE).read_bytes()))))
        return
    paths = changed_recipe_paths(
        os.environ.get("CI_BASE_SHA", ""),
        os.environ.get("CI_HEAD_SHA", ""),
    )
    if paths:
        print("### Catalog recipe changes\n")
        print("Deployment requires a catalog rebuild.\n")
        for path in paths:
            print(f"- `{path}`")


if __name__ == "__main__":
    main()
