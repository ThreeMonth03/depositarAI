"""Print the packages of the Python that runs this, and its marker values.

It names each package again that comes without the text of its licence.
"""

import json
import os
import platform
import re
import sys
from importlib.metadata import distributions
from pathlib import Path


def has_licence(files) -> bool:
    paths = [
        Path(file.locate())
        for file in files or ()
        if re.match("licen[cs]e|copying", file.name, re.IGNORECASE)
    ]
    return any(path.is_file() and path.read_bytes().strip() for path in paths)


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
        "without_licence": sorted(
            dist.metadata["Name"]
            for dist in distributions()
            if not has_licence(dist.files)
        ),
    }


if __name__ == "__main__":
    print(json.dumps(python_inventory()))
