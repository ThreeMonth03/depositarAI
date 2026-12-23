"""Read package version sets from the Python and npm lockfiles."""

import json
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

PYTHON_LOCK = "dependencies/uv.lock"
NPM_LOCKS = (
    "web/package-lock.json",
    "scripts/ci/source/jscpd/package-lock.json",
)


def multi_versions(
    packages: Iterable[tuple[str, str]],
) -> dict[str, tuple[str, ...]]:
    versions: dict[str, set[str]] = defaultdict(set)
    for name, version in packages:
        versions[name].add(version)
    return {
        name: tuple(sorted(pins))
        for name, pins in sorted(versions.items())
        if len(pins) > 1
    }


def python_packages(lock: dict[str, Any]) -> Iterable[tuple[str, str]]:
    return (
        (package["name"], package["version"]) for package in lock["package"]
    )


def npm_packages(lock: dict[str, Any]) -> Iterable[tuple[str, str]]:
    # In lockfile v3 an alias carries the actual package name in its entry.
    # Skip the project itself and workspace links, which carry no version.
    return (
        (package.get("name", path.rsplit("node_modules/", 1)[-1]), version)
        for path, package in lock["packages"].items()
        if path and (version := package.get("version"))
    )


def npm_forks(locks: Iterable[bytes]) -> dict[str, tuple[str, ...]]:
    return multi_versions(
        pair for lock in locks for pair in npm_packages(json.loads(lock))
    )
