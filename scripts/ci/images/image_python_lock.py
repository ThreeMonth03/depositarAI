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
from pathlib import Path
from tempfile import TemporaryDirectory

from depositarai.serialization import strict_json
from scripts.ci.images import python_inventory, registry
from scripts.ci.install import install_python_profile
from scripts.ci.source import exception_list

ALLOWLIST = Path("scripts/ci/images/python-lock-allowlist.json")
PROFILES = {
    "conversation-api": ("python", ("api",)),
    "web": ("python", ("api", "web")),
    "reranker": ("/opt/conda/bin/python", ("reranker",)),
    "opensearch-search": ("python3", ()),
    "observability-python": ("python3", ()),
}
# The chart pins the observability image. Bake builds the others.
BUILD_PROFILES = PROFILES.keys() - {"observability-python"}
# Our programs can load packages under these licences, the last ones by the
# names that older packages use.
LICENCES = {
    "0BSD",
    "Apache-2.0",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "CC0-1.0",
    "MIT",
    "MPL-2.0",
    "PSF-2.0",
    "Zlib",
    "Apache 2.0 License",
    "Apache Software License",
    "BSD License",
    "ISC License (ISCL)",
    "MIT License",
    "Mozilla Public License 2.0 (MPL 2.0)",
}
DIST_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")
FIXED_VERSION = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.!+_-]*")


def distribution_index(rows) -> tuple[dict[str, str], list[str]]:
    packages = {}
    errors = []
    for name, version in rows:
        normalized = python_inventory.canonical_name(name)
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
        install_python_profile.export(uv, list(groups), lock)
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


def exception_keys(group):
    if group["image"] not in PROFILES:
        raise ValueError(f"expected an image from {[*PROFILES]}")
    for name, version in pinned_packages(group["packages"]).items():
        yield group["image"], name, version


def accepted_packages(path: Path, image: str) -> dict[str, str]:
    """Return the reviewed packages of an image that no lock names."""
    images = [group["image"] for group in strict_json(path.read_bytes())]
    if len(images) != len({*images}):
        raise ValueError(f"{path}: name each image once")
    listed = exception_list.read(path, exception_keys)
    return package_index(
        key[1:] for key, holds in listed.items() if holds and key[0] == image
    )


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
    source = Path(python_inventory.__file__).read_text()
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
    reviewed = accepted_packages(ALLOWLIST, name)
    result = compare(installed, expected, reviewed)
    errors = sorted(duplicates) + result.errors
    without = observed["without_licence"]
    # We choose the packages of the images that our lock names.
    if groups:
        # Transformers needs regex, which has a part of Python 1.6.
        old = {"CNRI-Python"} if name == "reranker" else set()
        errors += [f"no licence text of {package}" for package in without]
        errors += [
            f"check whether we may load {package}: {', '.join(names)}"
            for package, names in sorted(observed["licences"].items())
            if package in expected and not {*names} <= LICENCES | old
        ]
    print(
        json.dumps(
            {
                "image": name,
                "reference": image,
                "packages": sorted(listed),
                "matches": result.matches,
                "accepted": result.exceptions,
                "without_licence": without,
                "errors": errors,
            },
            sort_keys=True,
        ),
        flush=True,
    )
    return not errors


def scan() -> bool:
    name = os.environ["IMAGE_NAME"]
    if name not in PROFILES:
        return True
    if pin := os.environ.get("IMAGE_PIN"):
        return verify(name, pin)
    tools = Path(os.environ["RUNNER_TEMP"])
    image = (tools / "image.id").read_text().strip()
    if not registry.IMAGE_ID.fullmatch(image):
        raise ValueError(f"{name}: expected a built image ID")
    if PROFILES[name][1]:
        subprocess.run(
            ["bash", "scripts/ci/install/install-tool.sh", "uv", str(tools)],
            check=True,
        )
        os.environ["PATH"] = str(tools) + os.pathsep + os.environ["PATH"]
    return verify(name, image)


if __name__ == "__main__":
    argparse.ArgumentParser(
        description="Check the scanned image that IMAGE_NAME names."
    ).parse_args()
    try:
        sys.exit(not scan())
    except subprocess.CalledProcessError as error:
        sys.exit(error.stderr or f"image Python lock: {error}")
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
        sys.exit(f"image Python lock: {error}")
