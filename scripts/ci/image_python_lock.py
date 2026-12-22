"""Check distributions on the service or probe interpreter's isolated sys.path.

Trivy inventories the whole image, including packages outside that path.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import tomllib

from scripts.ci import (
    ci_image_inventory,
    exception_registry,
    install_python_profile,
)
from search.operations import image_recipes

BAKE = image_recipes.BAKE
REGISTRY = Path("scripts/ci/exception-registry.toml")
SOURCE = "python-image-lock"
PROFILES = {
    "conversation-api": ("python", ("api",)),
    "web": ("python", ("api", "web")),
    "reranker": ("/opt/conda/bin/python", ("reranker",)),
    "opensearch-search": ("python3", ()),
    "observability-python": ("python3", ()),
}
OBSERVABILITY = "observability-python"
BUILD_PROFILES = PROFILES.keys() - {OBSERVABILITY}
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")
DIST_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
FIXED_VERSION = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.!+_-]*")


def canonical_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def distribution_index(rows) -> tuple[dict[str, str], list[str]]:
    packages = {}
    errors = []
    for name, version in rows:
        normalized = canonical_name(name)
        if not DIST_NAME.fullmatch(normalized) or not FIXED_VERSION.fullmatch(
            version
        ):
            raise ValueError(
                f"invalid distribution metadata: {name} {version}"
            )
        if normalized in packages:
            errors.append(
                f"duplicate distribution metadata: {normalized} "
                f"({packages[normalized]}, {version})"
            )
        else:
            packages[normalized] = version
    return packages, errors


def package_index(rows) -> dict[str, str]:
    packages, errors = distribution_index(rows)
    if errors:
        raise ValueError("\n".join(errors))
    return packages


def lock_packages(groups: tuple[str, ...], environment) -> dict[str, str]:
    if not groups:
        return {}
    uv = install_python_profile.pinned_uv()
    with TemporaryDirectory(prefix="image-python-lock-") as scratch:
        lock = Path(scratch) / "requirements.txt"
        install_python_profile.export(uv, None, list(groups), lock)
        packages = lock_pins(lock, environment)
    if not packages:
        raise ValueError(f"no applicable lock pins for {', '.join(groups)}")
    return packages


def lock_pins(path: Path, environment) -> dict[str, str]:
    rows = []
    for requirement in install_python_profile.active_requirements(
        path, environment
    ):
        parts = list(requirement.specifier)
        if (
            len(parts) != 1
            or parts[0].operator != "=="
            or requirement.url
            or not FIXED_VERSION.fullmatch(parts[0].version)
        ):
            raise ValueError(f"expected an exact locked pin: {requirement}")
        rows.append((requirement.name, parts[0].version))
    return package_index(rows)


def pinned_packages(pins: list[str]) -> dict[str, str]:
    if not isinstance(pins, list) or not pins:
        raise ValueError("review at least one exact distribution pin")
    if not all(isinstance(pin, str) for pin in pins):
        raise ValueError("review pins must be name==version strings")
    rows = []
    for pin in pins:
        name, _, version = pin.partition("==")
        if not DIST_NAME.fullmatch(name) or not FIXED_VERSION.fullmatch(
            version
        ):
            raise ValueError(f"expected an exact name==version pin: {pin}")
        rows.append((name, version))
    return package_index(rows)


def review_image(image: str, row: dict, today: date, *, strict: bool):
    if image not in PROFILES:
        raise ValueError(f"{SOURCE}: unknown image {image}")
    packages = pinned_packages(row["packages"])
    entry = exception_registry.temporary(image, row, today, strict=strict)
    return entry, packages


def lifecycle_entries(repo, source, today: date, strict: bool, base):
    previous = exception_registry.previous_reviews(repo, base, source.name)
    for image, review in source.reviews.items():
        row = {**review, "issue": source.issue}
        entry, packages = review_image(image, row, today, strict=strict)
        exception_registry.check_renewal(row, previous.get(image, {}))
        yield exception_registry.Entry(
            entry.key, entry.issue, entry.expires, len(packages)
        )


def registered_packages(registry: Path, image: str) -> dict[str, str]:
    sources = [
        source
        for source in tomllib.loads(registry.read_text())["source"]
        if source["name"] == SOURCE
    ]
    if not sources:
        return {}
    (source,) = sources
    if source["kind"] != exception_registry.TEMPORARY:
        raise ValueError(f"{SOURCE}: expected temporary risk acceptance")
    reviews = source["reviews"]
    if image not in reviews:
        return {}
    row = {**reviews[image], "issue": source["issue"]}
    _, packages = review_image(
        image,
        row,
        datetime.now(UTC).date(),
        strict=True,
    )
    return packages


@dataclass
class Comparison:
    matches: dict[str, str]
    exceptions: dict[str, str]
    errors: list[str]


def compare(
    installed: dict[str, str],
    locked: dict[str, str],
    reviewed: dict[str, str],
) -> Comparison:
    """Accept reviewed extras only when the installed version matches."""
    matches = {}
    exceptions = {}
    errors = []
    for name, pin in sorted(locked.items()):
        observed = installed.get(name)
        if observed == pin:
            matches[name] = pin
        elif observed is None:
            errors.append(f"missing {name}=={pin}")
        else:
            errors.append(f"{name}=={observed} differs from lock pin {pin}")
    for name in sorted(installed.keys() - locked.keys()):
        version = installed[name]
        if reviewed.get(name) == version:
            exceptions[name] = version
        else:
            errors.append(f"extra {name}=={version}")
    errors.extend(
        f"unused exception {name}=={reviewed[name]}"
        for name in sorted(reviewed.keys() - exceptions.keys())
    )
    return Comparison(matches, exceptions, errors)


def read_image(image: str, interpreter: str) -> dict:
    source = Path(ci_image_inventory.__file__).read_text()
    output = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--interactive",
            "--pull=never",
            "--network=none",
            "--read-only",
            "--entrypoint",
            interpreter,
            image,
            "-I",
            "-B",
            "-",
            "--python",
        ],
        input=source,
        capture_output=True,
        check=True,
        text=True,
        timeout=120,
    )
    return json.loads(output.stdout)


def verify(name: str, image: str) -> bool:
    interpreter, groups = PROFILES[name]
    observed = read_image(image, interpreter)
    listed = observed["packages"]
    installed, duplicates = distribution_index(listed)
    expected = lock_packages(groups, observed["environment"])
    reviewed = registered_packages(REGISTRY, name)
    result = compare(installed, expected, reviewed)
    errors = sorted(duplicates) + result.errors
    print(
        json.dumps(
            {
                "image": name,
                "reference": image,
                "packages": sorted(listed),
                "matches": result.matches,
                "registered_exceptions": result.exceptions,
                "errors": errors,
            },
            sort_keys=True,
        ),
        flush=True,
    )
    return not errors


def observability_bake(scratch: Path) -> Path:
    from scripts.ci import container_inventory

    (image,) = (
        row
        for row in container_inventory.auxiliary_pins()
        if row["name"] == OBSERVABILITY
    )
    # Re-export the chart image through Bake without maintaining a second pin.
    path = scratch / "observability.json"
    target = {
        "context": ".",
        "dockerfile-inline": f"FROM {image['pin']}\n",
        "platforms": [image["platform"]],
        "tags": ["depositarai-observability-python:${IMAGE_TAG}"],
    }
    path.write_text(json.dumps({"target": {OBSERVABILITY: target}}))
    return path


def bake(targets: list[str]) -> bool:
    requested = targets or ["python-lock", OBSERVABILITY]
    selected = targets or sorted(PROFILES)
    with TemporaryDirectory(prefix="image-python-bake-") as scratch:
        files = ["--file", str(BAKE)]
        if OBSERVABILITY in selected:
            files.extend(("--file", str(observability_bake(Path(scratch)))))
        metadata = Path(scratch) / "metadata.json"
        subprocess.run(
            [
                "docker",
                "buildx",
                "bake",
                *files,
                "--load",
                "--metadata-file",
                str(metadata),
                *requested,
            ],
            env={
                **os.environ,
                **image_recipes.recipe_variables(
                    Path.cwd(), json.loads(BAKE.read_bytes()), selected
                ),
            },
            check=True,
        )
        built = json.loads(metadata.read_text())
    results = []
    for name in selected:
        record = built[name]
        # The classic store uses config IDs. Containerd may use indexes.
        image = record.get("containerimage.config.digest") or record.get(
            "containerimage.digest", ""
        )
        if not IMAGE_ID.fullmatch(image):
            raise ValueError(f"{name}: expected a built image ID from Bake")
        results.append(verify(name, image))
    return all(results)


def scan() -> bool:
    name = os.environ["IMAGE_NAME"]
    if name not in PROFILES:
        return True
    if pin := os.environ.get("IMAGE_PIN"):
        return verify(name, pin)
    tools = Path(os.environ["RUNNER_TEMP"])
    image = (tools / "image.id").read_text().strip()
    if not IMAGE_ID.fullmatch(image):
        raise ValueError(f"{name}: expected a built image ID")
    if PROFILES[name][1]:
        subprocess.run(
            ["bash", "scripts/ci/install-uv.sh", str(tools)], check=True
        )
        os.environ["PATH"] = str(tools) + os.pathsep + os.environ["PATH"]
    return verify(name, image)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="mode", required=True)
    subcommands.add_parser(
        "scan", help="verify the selected scan matrix image"
    )
    build = subcommands.add_parser("bake", help="build and check Bake targets")
    build.add_argument("targets", metavar="TARGET", nargs="*")
    check = subcommands.add_parser("verify", help="check a local image")
    check.add_argument("name", choices=sorted(PROFILES))
    check.add_argument("image")
    args = parser.parse_args()
    if args.mode == "scan":
        return int(not scan())
    if args.mode == "bake":
        if set(args.targets) - PROFILES.keys():
            parser.error("choose a Python image target")
        return int(not bake(args.targets))
    return int(not verify(args.name, args.image))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.CalledProcessError as error:
        sys.exit(error.stderr or f"image Python lock: {error}")
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        sys.exit(f"image Python lock: {error}")
