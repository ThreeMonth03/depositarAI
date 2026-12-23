"""Install and verify a named profile from the locked dependency project."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from importlib.metadata import distributions
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[2] / "dependencies"
PROFILES = HERE / "python-profiles.json"
PROBE = "import sys; print(sys.prefix); print(*sys.version_info[:3], sep='.')"


def pinned_uv() -> str:
    pin = re.search(
        r"(?m)^uv_version=(\S+)$", (HERE / "tools.env").read_text()
    )
    uv = shutil.which("uv")
    if pin is None or uv is None:
        raise ValueError(
            "Install the pinned uv with scripts/ci/install/install-uv.sh."
        )
    if subprocess.check_output([uv, "--version"], text=True).split()[:2] != [
        "uv",
        pin[1],
    ]:
        raise ValueError(
            f"uv {pin[1]} is required by scripts/ci/install/tools.env."
        )
    return uv


def python_info(python: str) -> tuple[Path, str]:
    prefix, version = subprocess.check_output(
        [python, "-I", "-B", "-c", PROBE], text=True
    ).splitlines()
    return Path(prefix).resolve(), version


def require_version(name: str, requested: str, version: str) -> None:
    rule, limit = requested[:2], tuple(map(int, requested[2:].split(".")))
    minor = tuple(map(int, version.split(".")[:2]))
    if (rule == "==" and minor == limit) or (rule == ">=" and minor >= limit):
        return
    raise ValueError(
        f"profile {name} requires Python {requested}, got {version}"
    )


def export(uv: str, python: str | None, groups: list[str], path: Path) -> None:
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
    ]
    # A frozen export retains all markers for the caller to evaluate.
    command.extend(
        ["--locked", "--python", python] if python else ["--frozen"]
    )
    for group in groups:
        command.extend(("--only-group", group))
    subprocess.run([*command, "-o", str(path)], check=True)


def pip_install(
    python: str, lock: Path, *options: str, reinstall: bool = True
) -> None:
    subprocess.run(
        [
            python,
            "-I",
            "-B",
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-deps",
            "--require-hashes",
            "--only-binary=:all:",
            *(["--force-reinstall"] if reinstall else []),
            *options,
            "-r",
            str(lock),
        ],
        check=True,
    )


def requirement_blocks(path: Path) -> dict[str, str]:
    blocks = {}
    for block in re.split(r"(?m)(?=^\w)", path.read_text()):
        if not block.strip():
            continue
        name, _, _ = block.partition("==")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
            raise ValueError("expected a version-pinned uv export")
        if name in blocks:
            # Allow multiple marker-disjoint pins for the same distribution.
            blocks[name] += block
        else:
            blocks[name] = block
    return blocks


def docs_exports(
    uv: str, python: str, requirements: Path
) -> tuple[Path, Path, Path]:
    backend = requirements.with_name("build-requirements.txt")
    export(uv, python, ["build-backend"], backend)
    packages = requirement_blocks(requirements)
    source = requirements.with_name("jieba.txt")
    source.write_text(packages.pop("jieba"))
    for name, block in requirement_blocks(backend).items():
        if packages.get(name) == block:
            del packages[name]
    wheels = requirements.with_name("wheels.txt")
    wheels.write_text("".join(packages.values()))
    return backend, wheels, source


def install_docs(
    python: str, version: str, exports: tuple[Path, Path, Path]
) -> None:
    backend, wheels, source = exports
    pip_install(python, backend)
    pip_install(python, wheels)
    cache = os.environ.get("PIP_CACHE_DIR")
    options = ["--no-cache-dir"]
    if cache:
        key = hashlib.sha256(
            backend.read_bytes() + source.read_bytes() + version.encode()
        ).hexdigest()
        options = ["--cache-dir", str(Path(cache) / "jieba" / key)]
    pip_install(
        python, source, "--no-binary=jieba", "--no-build-isolation", *options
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


def verify_inventory(requirements: Path) -> None:
    # Use the target pip's marker parser and the target's marker environment.
    from pip._vendor.packaging.utils import canonicalize_name

    installed = {
        canonicalize_name(dist.metadata["Name"]): dist.version
        for dist in distributions()
    }
    expected = list(active_requirements(requirements))
    if not expected:
        raise ValueError(
            "the profile exported no packages for this interpreter"
        )
    for requirement in expected:
        version = installed.get(canonicalize_name(requirement.name))
        if version is None or not requirement.specifier.contains(version):
            raise ValueError(
                f"installed {requirement.name}=={version}, "
                f"expected {requirement}"
            )


def target_python(python: str, current: Path, prefix: Path) -> str:
    if prefix == current:
        return python
    if prefix.exists() and (not prefix.is_dir() or any(prefix.iterdir())):
        raise ValueError(
            "the supplied interpreter does not belong to the prefix"
        )
    subprocess.run([python, "-I", "-B", "-m", "venv", str(prefix)], check=True)
    return str(prefix / "bin/python")


def install(
    name: str,
    profile: dict,
    python: str,
    prefix: Path,
    export_path: Path | None = None,
) -> None:
    current, version = python_info(python)
    require_version(name, profile["python"], version)
    uv = pinned_uv()
    with TemporaryDirectory(prefix="python-profile-") as scratch:
        requirements = Path(scratch) / "requirements.txt"
        export(uv, python, profile["groups"], requirements)
        docs = profile["artifacts"] == "jieba-source"
        sources = docs_exports(uv, python, requirements) if docs else None
        target = target_python(python, current, prefix)
        if sources is None:
            pip_install(target, requirements)
        else:
            install_docs(target, version, sources)
        subprocess.run(
            [target, "-I", "-B", __file__, "--verify", str(requirements)],
            check=True,
        )
        if export_path is None and (destination := profile.get("export")):
            export_path = prefix / destination
        if export_path is not None:
            shutil.copyfile(requirements, export_path)
        if sources is not None:
            shutil.copyfile(sources[0], prefix / sources[0].name)


def main() -> None:
    if sys.argv[1:2] == ["--verify"]:
        verify_inventory(Path(sys.argv[2]))
        return
    if sys.argv[1:2] == ["--install-export"]:
        # Keep distributions that already satisfy the export in this base.
        pip_install(
            sys.executable,
            Path(sys.argv[2]),
            "--no-cache-dir",
            reinstall=False,
        )
        return

    profiles = json.loads(PROFILES.read_text())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, choices=sorted(profiles))
    parser.add_argument("--python", required=True)
    parser.add_argument("--prefix", required=True, type=Path)
    parser.add_argument("--export", type=Path, help="override the export path")
    args = parser.parse_args()
    python = shutil.which(args.python)
    if python is None:
        parser.error("--python must select an executable interpreter")
    if not args.prefix.is_absolute():
        parser.error("--prefix must be absolute")
    install(
        args.profile,
        profiles[args.profile],
        os.path.abspath(python),
        args.prefix.resolve(),
        args.export,
    )


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
    except (OSError, ValueError) as error:
        sys.exit(f"install-python-profile: {error}")
