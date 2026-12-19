"""Record package inventories for staged environments and built images."""

import json
import os
import platform
import sys
from importlib.metadata import distributions
from pathlib import Path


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
    }


def main() -> None:
    if sys.argv[1:] == ["--python"]:
        print(json.dumps(python_inventory()))
        return
    entries = {
        str(path.parent): json.loads(path.read_text())
        for path in sorted(Path.cwd().glob("**/packages.json"))
        if "node_modules" not in path.parts
    }
    Path("inventory.json").write_text(json.dumps(entries, indent=2) + "\n")


if __name__ == "__main__":
    main()
