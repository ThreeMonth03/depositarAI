"""List the published images that nothing needs any more, or delete them.

Each release is recorded as a GitHub deployment. An image stays if a commit
since the oldest release that the site may still use has its recipe. So a
forgotten record keeps more images, and without any record all of them stay.
The recipes of public releases stay even after the site has moved on.
"""

import json
import os
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from operator import itemgetter
from pathlib import Path
from tempfile import TemporaryDirectory

from depositarai.operations import image_registry
from scripts.ci.runner import ci_image

ROOT = Path.cwd()
DEPLOYMENTS = "deployments?environment=live&per_page=100"
# A standby copy of the API can run an earlier release than the site. The next
# refresh replaces it, and an alert reports two days without a refresh.
KEEP_RELEASES = timedelta(days=30)
KEEP_NEWEST = 5
# A queued CI job, or a release that is not recorded yet, can still need these.
KEEP_YOUNG = timedelta(days=14)
# The office listener runs an image that a person pins for months.
PINNED_BY_HAND = "public-edge"
# Commits before the rename have the package in the folder "search". Keep both
# names until no release in use is older than the rename, at least 30 days.
PRINT_RECIPES = (
    "import json, os; from importlib import import_module; "
    "package = 'search' if os.path.isdir('search') else 'depositarai'; "
    "module = import_module(package + '.operations.recipe_hash'); "
    "recipes = module.published_recipes(); "
    "print(json.dumps(recipes))"
)
PRINT_CI_KEY = (
    "from pathlib import Path; from scripts.ci.runner import ci_image; "
    "print(ci_image.image_key(Path.cwd()))"
)


def run(*command, **options):
    return subprocess.run(
        command,
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        timeout=120,
        **options,
    ).stdout


def rows(path):
    pages = json.loads(run("gh", "api", path, "--paginate", "--slurp"))
    return [row for page in pages for row in page]


def releases_in_use(records, now):
    """Name every release of the period, and always the last two."""
    commits = []
    for record in sorted(records, key=itemgetter("created_at"), reverse=True):
        if record["sha"] not in commits:
            commits.append(record["sha"])
        # This release was already live when the period began.
        released = datetime.fromisoformat(record["created_at"])
        if len(commits) > 1 and released < now - KEEP_RELEASES:
            break
    return commits


def recipes_since(releases, root=ROOT):
    """Keep the live history and each public tag, without the gaps."""
    history = run("git", "rev-list", "--first-parent", "HEAD", cwd=root)
    history = history.split()
    oldest = max(history.index(release) for release in releases)
    tagged = set(
        run("git", "rev-list", "--no-walk", "--tags=v*", cwd=root).split()
    )
    commits = history[: oldest + 1]
    for commit in sorted(tagged - set(commits)):
        # Run historical code only from commits that main contains.
        run("git", "merge-base", "--is-ancestor", commit, "HEAD", cwd=root)
        commits.append(commit)
    recipes = defaultdict(set)
    environment = {**os.environ, "PYTHONPATH": "src"}
    with TemporaryDirectory() as tree:
        run("git", "clone", "--quiet", "--shared", str(root), tree)
        for commit in commits:
            run("git", "checkout", "--quiet", commit, cwd=tree)
            # Each commit computes its own recipes.
            program = (sys.executable, "-B", "-c", PRINT_RECIPES)
            output = run(*program, cwd=tree, env=environment)
            for name, recipe in json.loads(output).items():
                recipes[name].add(recipe)
            if commit in tagged:
                key = run(
                    sys.executable,
                    "-B",
                    "-c",
                    PRINT_CI_KEY,
                    cwd=tree,
                    env=environment,
                )
                recipes["ci"].add(key.strip())
    return recipes


def tags_of(version):
    return version["metadata"]["container"]["tags"]


def old_versions(versions, needed, now):
    """Leave out new versions, needed tags and versions without a tag.

    A site can run an image that lost its tag to a second build of its recipe.
    The signature of an image has its own tag, and goes only with the image.
    """
    signatures = {
        tag: version
        for version in versions
        for tag in tags_of(version)
        if tag.startswith("sha256-")
    }
    images = [
        version
        for version in versions
        if signatures.keys().isdisjoint(tags_of(version))
    ]
    images.sort(key=itemgetter("created_at"), reverse=True)
    for version in images[KEEP_NEWEST:]:
        tags = tags_of(version)
        created = datetime.fromisoformat(version["created_at"])
        young = created > now - KEEP_YOUNG
        if any(tag.startswith("v") for tag in tags):
            continue
        if tags and needed.isdisjoint(tags) and not young:
            if signature := signatures.get(version["name"].replace(":", "-")):
                yield signature
            yield version


def main():
    delete = os.environ.get("DELETE_OLD_IMAGES") == "true"
    records = rows(f"repos/{os.environ['GITHUB_REPOSITORY']}/{DEPLOYMENTS}")
    if not records:
        print("No release is recorded, so every image stays.")
        return
    now = datetime.now(timezone.utc)
    releases = releases_in_use(records, now)
    print("Releases that the site may use:", *releases)
    needed = recipes_since(releases)
    needed["ci"].add(ci_image.image_key(ROOT))
    for name, tags in sorted(needed.items()):
        if name == PINNED_BY_HAND:
            continue
        owner, package = image_registry.package(name).split("/")
        path = f"users/{owner}/packages/container/{package}/versions"
        versions = rows(f"{path}?per_page=100")
        old = list(old_versions(versions, tags, now))
        print(f"{package}: {len(old)} of {len(versions)} versions are old")
        for version in old:
            print(f"  {version['created_at']} {version['name']}")
            if delete:
                target = f"{path}/{version['id']}"
                run("gh", "api", "--method", "DELETE", target)
    print("Deleted them." if delete else "Deleted nothing.")


if __name__ == "__main__":
    main()
