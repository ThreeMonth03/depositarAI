"""Require a new catalog recipe version when the catalog would change."""

import ast
import os
import re
import subprocess

from depositarai.operations import dockerfile
from scripts.ci.source.catalog_recipe_output import sample_digest

IDENTITY = "src/depositarai/catalog/build/identity.py"
OPENSEARCH_DOCKERFILE = "deploy/docker/opensearch/Dockerfile"
OPENSEARCH_SETTINGS = "deploy/config/opensearch/opensearch.yml"
OPENSEARCH_DICTIONARIES = ":(glob)deploy/config/opensearch/dictionary/**/*.txt"
OPENSEARCH_ASSETS = (
    OPENSEARCH_DICTIONARIES,
    OPENSEARCH_SETTINGS,
    "deploy/docker/opensearch/.dockerignore",
    "deploy/docker/opensearch/opensearch_healthcheck.py",
)
# Every data file of the build, such as the tables of places and areas. The
# sample catalog can't contain each of their rows.
BUILD_DATA = (
    "src/depositarai/catalog",
    "src/depositarai/operations/catalog",
    # Only the translation worker reads this table, after the build.
    ":(exclude)src/depositarai/catalog/region_data/features.tsv",
    ":(exclude)*.py",
    ":(exclude)*.md",
)
SHA = re.compile(r"[0-9a-f]{40}")


def git(*args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", *args],
        stderr=subprocess.PIPE,
        timeout=10,
    )


def version_record(raw):
    fields = {}
    for node in ast.parse(raw).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id in {
                "RECIPE_VERSION",
                "SAMPLE_SHA256",
            }:
                fields[target.id] = ast.literal_eval(node.value)
    version, digest = fields.get("RECIPE_VERSION"), fields.get("SAMPLE_SHA256")
    if type(version) is not int or version < 1:
        raise ValueError("catalog recipe version must be a positive integer")
    if not isinstance(digest, str) or not re.fullmatch(
        r"[0-9a-f]{64}", digest
    ):
        raise ValueError("catalog recipe sample digest is invalid")
    return version, digest


def _committed_record(commit):
    return version_record(git("show", f"{commit}:{IDENTITY}"))


def _opensearch_image_inputs(commit):
    source = git("show", f"{commit}:{OPENSEARCH_DOCKERFILE}").decode("utf-8")
    rows = tuple(dockerfile.instructions(source))
    # The parser skips heredoc bodies.
    if any(row.heredocs for row in rows):
        return (source,)
    return tuple(f"{row.command} {row.arguments}" for row in rows)


def _changed_files(base, head, *paths):
    names = git("diff", "--name-only", "-z", base, head, "--", *paths)
    return names.decode("utf-8").split("\0")[:-1]


def _opensearch_changed(base, head):
    return bool(_changed_files(base, head, *OPENSEARCH_ASSETS)) or (
        _opensearch_image_inputs(base) != _opensearch_image_inputs(head)
    )


def check_recipe(base, head, sample_digest):
    if not SHA.fullmatch(base) or not SHA.fullmatch(head):
        raise ValueError("invalid CI commit")
    if git("rev-parse", "HEAD").strip().decode("ascii") != head:
        raise ValueError("catalog recipe check requires the head checkout")
    current = _committed_record(head)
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
        if changed := _changed_files(base, head, *BUILD_DATA):
            raise ValueError(
                f"changing {', '.join(changed)} needs a version bump, "
                "because the catalog is built from it"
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
    try:
        version, digest = check_recipe(base, head, sample_digest)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    print(f"Catalog recipe {version} sample verified ({digest}).")


if __name__ == "__main__":
    main()
