"""Report and check catalog recipe changes in pull requests."""

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

RECIPE = "search/operations/catalog/backend.py"
GROUPS = {"STAGED_FILES", "BUILD_FILES", "DATA_FILES"}
IDENTITY = "search/catalog/build/identity.py"
OPENSEARCH_DOCKERFILE = "deploy/docker/opensearch/Dockerfile"
OPENSEARCH_SETTINGS = "deploy/config/opensearch/opensearch.yml"
OPENSEARCH_DICTIONARIES = ":(glob)deploy/config/opensearch/dictionary/**/*.txt"
OPENSEARCH_ASSETS = (
    OPENSEARCH_DICTIONARIES,
    OPENSEARCH_SETTINGS,
    "deploy/docker/opensearch/.dockerignore",
    "deploy/docker/opensearch/opensearch_healthcheck.py",
)
DOCKERFILE_DIRECTIVE = re.compile(
    r"^[ \t]*#[ \t]*(?:syntax|escape|check)[ \t]*=[^\r\n]*", re.I | re.M
)
SHA = re.compile(r"[0-9a-f]{40}")
PATH = re.compile(r"[a-zA-Z0-9_./-]+")


def git(*args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", *args],
        stderr=subprocess.PIPE,
        timeout=10,
    )


def recipe_groups(raw):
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
    return groups


def recipe_paths(raw):
    return set().union(*recipe_groups(raw).values())


def changed_recipe_paths(base, head):
    if not SHA.fullmatch(base) or not SHA.fullmatch(head):
        raise ValueError("invalid CI commit")
    paths = recipe_paths(git("show", f"{base}:{RECIPE}"))
    paths.update(recipe_paths(git("show", f"{head}:{RECIPE}")))
    diff = git(
        "diff",
        "--no-renames",
        "--name-only",
        "-z",
        base,
        head,
        "--",
        *sorted(paths),
        *OPENSEARCH_ASSETS,
    )
    return sorted(
        path
        for path in diff.decode("utf-8").split("\0")
        if PATH.fullmatch(path)
    )


def version_record(raw, *, allow_legacy=False):
    fields = {}
    for node in ast.parse(raw).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id in {
                "RECIPE_VERSION",
                "SAMPLE_SHA256",
            }:
                fields[target.id] = ast.literal_eval(node.value)
    if not fields and allow_legacy:
        return 0, None
    version, digest = fields.get("RECIPE_VERSION"), fields.get("SAMPLE_SHA256")
    if type(version) is not int or version < 1:
        raise ValueError("catalog recipe version must be a positive integer")
    if not isinstance(digest, str) or not re.fullmatch(
        r"[0-9a-f]{64}", digest
    ):
        raise ValueError("catalog recipe sample digest is invalid")
    return version, digest


def _committed_record(commit):
    if git("ls-tree", "--name-only", commit, "--", IDENTITY):
        return version_record(
            git("show", f"{commit}:{IDENTITY}"), allow_legacy=True
        )
    return 0, None


def _opensearch_image_inputs(commit):
    from search.operations import dockerfile

    source = git("show", f"{commit}:{OPENSEARCH_DOCKERFILE}").decode("utf-8")
    rows = tuple(dockerfile.instructions(source))
    # The parser skips heredoc bodies and directive placement affects builds.
    if DOCKERFILE_DIRECTIVE.search(source) or any(
        row.heredocs for row in rows
    ):
        return (source,)
    return tuple(f"{row.command} {row.arguments}" for row in rows)


def _opensearch_changed(base, head):
    analysis = git(
        "diff",
        "--name-only",
        base,
        head,
        "--",
        *OPENSEARCH_ASSETS,
    )
    return bool(analysis) or (
        _opensearch_image_inputs(base) != _opensearch_image_inputs(head)
    )


def check_recipe(base, head, sample_digest):
    if not SHA.fullmatch(base) or not SHA.fullmatch(head):
        raise ValueError("invalid CI commit")
    if git("rev-parse", "HEAD").strip().decode("ascii") != head:
        raise ValueError("catalog recipe check requires the head checkout")
    current = version_record(git("show", f"{head}:{IDENTITY}"))
    previous = _committed_record(base)
    if current[0] < previous[0]:
        raise ValueError("catalog recipe version went backwards")
    if current[0] == previous[0]:
        if current[1] != previous[1]:
            raise ValueError(
                "changing the recorded sample needs a version bump"
            )
        if _opensearch_changed(base, head):
            raise ValueError(
                "changing OpenSearch image inputs or analysis files needs "
                "a version bump"
            )
    if sample_digest() != current[1]:
        raise ValueError(
            "catalog recipe sample output changed; verify the change, bump "
            "RECIPE_VERSION and record the new sample digest"
        )
    return current


def main():
    base = os.environ.get("CI_BASE_SHA", "")
    head = os.environ.get("CI_HEAD_SHA", "")
    if sys.argv[1:] == ["--paths"]:
        print(json.dumps(sorted(recipe_paths(Path(RECIPE).read_bytes()))))
        return
    if sys.argv[1:] == ["--check"]:
        from scripts.ci.catalog_recipe_output import sample_digest

        try:
            version, digest = check_recipe(base, head, sample_digest)
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
        print(f"Catalog recipe {version} sample verified ({digest}).")
        return
    paths = changed_recipe_paths(base, head)
    if paths:
        print("### Catalog recipe changes\n")
        previous, _ = _committed_record(base)
        current, _ = _committed_record(head)
        print(f"K3s catalog recipe version ({previous} → {current}).\n")
        for path in paths:
            print(f"- `{path}`")


if __name__ == "__main__":
    main()
