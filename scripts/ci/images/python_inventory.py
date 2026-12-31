"""Print the packages of the Python that runs this, and its marker values.

It gives the name of each licence, and each package without the text of one.
"""

import json
import os
import platform
import re
import sys
from importlib.metadata import distributions
from pathlib import Path

# Our images keep the texts here that packages lack.
ADDED = Path("/usr/share/licenses")


def canonical_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def has_text(path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    raw = path.read_bytes()
    return bool(raw.strip()) and b"\0" not in raw


def has_licence(dist) -> bool:
    files = dist.files or []
    # A package that only names other packages has no files to license.
    if files and all(file.parts[0].endswith(".dist-info") for file in files):
        return True
    paths = [
        Path(file.locate())
        for file in files
        if re.match("licen[cs]e|copying", file.name, re.IGNORECASE)
    ]
    paths.append(ADDED / canonical_name(dist.metadata["Name"]) / "LICENSE")
    return any(map(has_text, paths))


def licence_names(dist) -> list:
    """Read the names that the package itself gives, in one of three places."""
    meta = dist.metadata
    if expression := meta.get("License-Expression"):
        return re.split(" AND | OR ", expression)
    names = [
        classifier.split(" :: ")[-1]
        for classifier in meta.get_all("Classifier") or []
        if classifier.startswith("License :: ")
    ]
    return names or re.split(" AND | OR ", meta.get("License", ""))


def python_inventory() -> dict:
    implementation = sys.implementation.version
    implementation_version = ".".join(map(str, implementation[:3]))
    if implementation.releaselevel != "final":
        implementation_version += implementation.releaselevel[0] + str(
            implementation.serial
        )
    return {
        "environment": {
            "implementation_name": sys.implementation.name,
            "implementation_version": implementation_version,
            "os_name": os.name,
            "platform_machine": platform.machine(),
            "platform_release": platform.release(),
            "platform_system": platform.system(),
            "platform_version": platform.version(),
            "platform_python_implementation": platform.python_implementation(),
            "python_full_version": platform.python_version(),
            "python_version": ".".join(map(str, sys.version_info[:2])),
            "sys_platform": sys.platform,
        },
        "packages": [
            (dist.metadata["Name"], dist.version) for dist in distributions()
        ],
        "licences": {
            canonical_name(dist.metadata["Name"]): licence_names(dist)
            for dist in distributions()
        },
        "without_licence": sorted(
            dist.metadata["Name"]
            for dist in distributions()
            if not has_licence(dist)
        ),
    }


if __name__ == "__main__":
    print(json.dumps(python_inventory()))
