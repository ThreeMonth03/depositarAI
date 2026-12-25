"""Install an exported list of locked packages in an image."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[2] / "dependencies"


def pinned_uv() -> str:
    pin = re.search(
        r"(?m)^uv_version=(\S+)$", (HERE / "tools.env").read_text()
    )
    uv = shutil.which("uv")
    if pin is None or uv is None:
        raise ValueError(
            "Install the pinned uv with "
            "'bash scripts/ci/install/install-tool.sh uv DIRECTORY'."
        )
    if subprocess.check_output([uv, "--version"], text=True).split()[:2] != [
        "uv",
        pin[1],
    ]:
        raise ValueError(
            f"uv {pin[1]} is required by scripts/ci/install/tools.env."
        )
    return uv


def export(uv: str, groups: list[str], path: Path) -> None:
    command = [
        uv,
        "export",
        "--offline",
        "--no-python-downloads",
        "--project",
        str(PROJECT),
        "--quiet",
        "--no-header",
        "--no-annotate",
        # This keeps all markers, and the caller evaluates them.
        "--frozen",
    ]
    for group in groups:
        command.extend(("--only-group", group))
    subprocess.run([*command, "-o", str(path)], check=True)


def pip_install(lock: str) -> None:
    # Keep packages of the base image that already satisfy the list.
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-deps",
            "--require-hashes",
            "--only-binary=:all:",
            "--no-cache-dir",
            "-r",
            lock,
        ],
        check=True,
    )


def active_requirements(requirements: Path, environment=None):
    """Yield pins whose markers apply to the selected interpreter."""
    from pip._vendor.packaging.requirements import Requirement

    for line in requirements.read_text().splitlines():
        if not line or line[0].isspace():
            continue
        requirement = Requirement(line.split(" --hash=", 1)[0].rstrip(" \\"))
        marker = requirement.marker
        if marker is None or marker.evaluate(environment):
            yield requirement


def main() -> None:
    if len(sys.argv) != 3 or sys.argv[1] != "--install-export":
        sys.exit("Usage: install_python_profile.py --install-export FILE")
    pip_install(sys.argv[2])


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
