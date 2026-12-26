"""Build the pinned CI image and run checks with the locked packages in it."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from depositarai.operations import image_recipes
from scripts.ci.images import registry

ROOT = Path.cwd()
DOCKERFILE = Path(image_recipes.bake()["target"]["ci"]["dockerfile"])
TOOLS = Path("scripts/ci/install/tools.env")
OS_PACKAGES = Path("scripts/ci/install/os-packages/noble.packages")
EXTRACTOR = Path("deploy/docker/extractor")
DOCKERIGNORE = DOCKERFILE.with_suffix(".dockerignore")
PACKAGES = Path("scripts/ci/install/packages.sh")
ENVIRONMENT = Path("/opt/ci-env")
LOCAL_CACHE_ROOT = Path("/var/tmp")
SOCKET = Path("/var/run/docker.sock")
CI_SLICE = "depositarai-ci.slice"
# The locked packages of a run depend on these files and on the CI image.
PACKAGE_INPUTS = (
    PACKAGES,
    Path("dependencies/pyproject.toml"),
    Path("dependencies/uv.lock"),
)
# A run removes the packages that no run has used for so long.
UNUSED_SECONDS = 3 * 24 * 60 * 60
NETWORK_PROBE_TARGET = "/opt/ci-image-probe.py"
NETWORK_PROBE = ["python3", "-I", "-B", NETWORK_PROBE_TARGET]
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")


def files_digest(root: Path, files: tuple[Path, ...]) -> str:
    """Hash sorted relative paths and contents with unambiguous boundaries."""
    digest = hashlib.sha256()
    for relative in sorted(files):
        content = (root / relative).read_bytes()
        digest.update(relative.as_posix().encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(content).digest())
    return digest.hexdigest()


def image_key(root: Path) -> str:
    installers = tuple(
        path.relative_to(root)
        for path in root.glob("scripts/ci/install/install-*.sh")
    )
    return files_digest(
        root,
        (
            DOCKERFILE,
            DOCKERIGNORE,
            TOOLS,
            OS_PACKAGES,
            EXTRACTOR / "install-jars.sh",
            EXTRACTOR / "jars.lock",
            *installers,
        ),
    )


def tag(root: Path) -> str:
    return "depositarai-ci:" + image_key(root)


def arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ci-image.sh",
        description="Build and use the pinned Linux amd64 CI environment.",
        epilog=(
            "make test, make format and make ci-dev start test, format and "
            "dev. Only GitHub starts publish. "
            "CI_IMAGE_CACHE selects the folder of the locked packages "
            "(default: a private directory under /var/tmp)."
        ),
    )
    children = parser.add_subparsers(dest="action", required=True)
    children.add_parser("keys", help="print the key of the CI image")
    children.add_parser(
        "tag", help="print the image tag, which remote runners pull"
    )
    children.add_parser("build", help="build the image if its tag is absent")
    return parser.parse_args(argv)


def image_id(image_tag: str) -> str | None:
    result = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image_tag],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
        text=True,
    )
    if result.returncode:
        return None
    identity = result.stdout.strip()
    if not IMAGE_ID.fullmatch(identity):
        raise ValueError("Docker returned an invalid image ID")
    return identity


def build(image_tag: str) -> str:
    identity = image_id(image_tag)
    if identity:
        return identity
    target = json.loads((ROOT / registry.BAKE).read_bytes())["target"]["ci"]
    context = ROOT / target["context"]
    # Bake cannot set the parent cgroup that limits the CPUs of build steps.
    subprocess.run(
        [
            "docker",
            "build",
            f"--cgroup-parent={CI_SLICE}",
            "--platform",
            ",".join(target["platforms"]),
            "--file",
            str(context / target["dockerfile"]),
            "--tag",
            image_tag,
            str(context),
        ],
        check=True,
    )
    return require_image(image_tag)


def require_image(image_tag: str) -> str:
    identity = image_id(image_tag)
    if not identity:
        raise ValueError(f"image {image_tag} is absent; run ci-image.sh build")
    return identity


def mount(source: Path, target: Path, *, readonly: bool = False) -> list[str]:
    if any(character in str(source) + str(target) for character in ",\n\r"):
        raise ValueError("Docker bind paths cannot contain commas or newlines")
    options = f"type=bind,src={source},dst={target}"
    return ["--mount", options + (",readonly" if readonly else "")]


def slice_cpus() -> set[int]:
    """Read which CPUs the host reserves for CI. Empty means no limit."""
    names = ("EffectiveCPUs", "AllowedCPUs")
    options = [f"--property={name}" for name in names]
    try:
        shown = subprocess.run(
            ["systemctl", "show", *options, "--value", CI_SLICE],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            text=True,
        ).stdout
    except FileNotFoundError:
        return set()
    # An idle slice has no effective CPUs yet, only the configured ones.
    limits = []
    for line in shown.splitlines():
        cpus: set[int] = set()
        for part in re.split(r"[\s,]+", line.strip()):
            if part:
                first, _, last = part.partition("-")
                cpus.update(range(int(first), int(last or first) + 1))
        if cpus:
            limits.append(cpus)
    return set.intersection(*limits) if limits else set()


def cpu_options() -> list[str]:
    """Keep a container on the CPUs of the caller, as taskset sets them.

    Linux ignores a choice that shares no CPU with the slice. The container
    would then run on all CPUs of the slice, so stop instead.
    """
    chosen = os.sched_getaffinity(0)
    if len(chosen) == os.cpu_count():
        return []
    reserved = slice_cpus()
    usable = chosen & reserved if reserved else chosen
    if not usable:
        raise ValueError(
            f"this host runs CI on CPUs {number_list(reserved)}, but you "
            f"chose {number_list(chosen)}; choose some of the CI CPUs"
        )
    return ["--cpuset-cpus", number_list(usable)]


def number_list(numbers: set[int]) -> str:
    return ",".join(map(str, sorted(numbers)))


def docker_run(
    network: str,
    *,
    socket: Path | None = None,
    temporary_at_tmp: Path | None = None,
) -> list[str]:
    user = os.getuid()
    if not user:
        raise ValueError("run the CI image as an unprivileged host user")
    args = [
        "docker",
        "run",
        f"--cgroup-parent={CI_SLICE}",
        *cpu_options(),
        "--rm",
        "--init",
        "--pull",
        "never",
        "--read-only",
        "--network",
        network,
        "--runtime",
        "runc",
        "--user",
        f"{user}:{os.getgid()}",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--env",
        "HOME=/tmp",
    ]
    if temporary_at_tmp is None:
        args += ["--tmpfs", "/tmp:rw,nosuid,nodev,exec,mode=1777"]
    else:
        args += mount(temporary_at_tmp, Path("/tmp"))
    if socket is not None:
        metadata = socket.stat()
        if not stat.S_ISSOCK(metadata.st_mode):
            raise ValueError(f"expected a Docker Unix socket at {socket}")
        args += ["--group-add", str(metadata.st_gid), *mount(socket, SOCKET)]
    return args


def git_mounts(checkout: Path) -> list[str]:
    """Mount the Git directories that a linked worktree keeps elsewhere."""
    git_dirs = subprocess.check_output(
        [
            "git",
            "-C",
            str(checkout),
            "rev-parse",
            "--path-format=absolute",
            "--git-dir",
            "--git-common-dir",
            "--show-toplevel",
        ],
        text=True,
    ).splitlines()
    git_dir, common_dir, top_level = (
        Path(path).resolve() for path in git_dirs
    )
    if checkout != top_level:
        raise ValueError("expected the root of a Git checkout")
    args = []
    if not common_dir.is_relative_to(checkout):
        args += mount(common_dir, common_dir, readonly=True)
    if not (
        git_dir.is_relative_to(common_dir) or git_dir.is_relative_to(checkout)
    ):
        args += mount(git_dir, git_dir, readonly=True)
    return args


def checkout_mount(
    checkout: Path, *, readonly: bool, scratch: Path | None = None
) -> list[str]:
    args = git_mounts(checkout)
    # A snapshot inside scratch already has a writable parent bind.
    if readonly or scratch is None or not checkout.is_relative_to(scratch):
        args += mount(checkout, checkout, readonly=readonly)
    return args


def make_targets(args: list[str], temporary: Path) -> None:
    """Create the targets of mounts inside /tmp, such as a checkout there.

    Docker would create them as root, and then the caller can't delete them.
    """
    for arg in args:
        target = Path(arg.partition(",dst=")[2].removesuffix(",readonly"))
        if Path("/tmp") in target.parents:
            folder = temporary / target.relative_to("/tmp")
            folder.mkdir(parents=True, exist_ok=True)


def install_packages(
    checkout: Path, destination: Path, identity: str, project: str = ""
) -> None:
    names = [Path(project).name] if project else ["checks", "docs"]
    source = Path("/source")
    # The downloads go to a disk and disappear with this folder.
    with TemporaryDirectory(prefix="packages-", dir=destination.parent) as tmp:
        command = [
            *docker_run("bridge", temporary_at_tmp=Path(tmp)),
            *mount(checkout, source, readonly=True),
            *mount(destination, ENVIRONMENT),
            *("--workdir", str(source)),
            identity,
            *("nice", "-n", "19", "bash", str(PACKAGES)),
            str(ENVIRONMENT),
            *names,
        ]
        subprocess.run(command, check=True, stdout=sys.stderr)


def locked_packages(checkout: Path, identity: str, project: str = "") -> Path:
    """Share the Python environment or one npm project by lock and image."""
    cache = cache_dir()
    inputs = PACKAGE_INPUTS
    if project:
        root = Path(project)
        inputs = (PACKAGES, root / "package.json", root / "package-lock.json")
    key = files_digest(checkout, inputs)
    destination = cache / f"packages-{key}-{identity[-12:]}"
    if not destination.exists():
        with TemporaryDirectory(prefix="packages-", dir=cache) as new:
            install_packages(checkout, Path(new), identity, project)
            # Another run may have installed them in the meantime.
            with suppress(OSError):
                Path(new).rename(destination)
    os.utime(destination)
    for folder in cache.glob("packages-*"):
        with suppress(FileNotFoundError):
            if folder.stat().st_mtime < time.time() - UNUSED_SECONDS:
                shutil.rmtree(folder)
    return destination


# These lanes find their npm packages in the checkout.
NPM_PROJECTS = {
    "duplication": "scripts/ci/source/jscpd",
    "website-browser": "web",
    "web-specs": "web",
    "web-static": "web",
}


def run_command(
    checkout: Path,
    packages: Path,
    scratch: Path,
    identity: str,
    lane: str,
    command: list[str],
    temporary: Path | None = None,
    *,
    socket: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> list[str]:
    args = docker_run(
        "host" if socket else "none",
        socket=socket,
        temporary_at_tmp=temporary,
    )
    args += checkout_mount(checkout, readonly=False, scratch=scratch)
    args += mount(packages, ENVIRONMENT, readonly=True)
    args += mount(scratch, scratch)
    if temporary and scratch not in temporary.parents:
        args += mount(temporary, temporary)
    if lane == "network-probe":
        script = ROOT / "scripts/ci/runner/ci_image_probe.py"
        # Mount setup can create a root-owned target in a host-backed parent.
        args += mount(script, Path(NETWORK_PROBE_TARGET), readonly=True)
    if project := NPM_PROJECTS.get(lane):
        modules = checkout / project / "node_modules"
        modules.mkdir(exist_ok=True)
        npm = locked_packages(checkout, identity, project)
        locked = npm / modules.parent.name / "node_modules"
        args += mount(locked, modules, readonly=True)
    if temporary:
        make_targets(args, temporary)
    environment = {
        # Tools such as Prettier change their output for CI. GITHUB_ACTIONS
        # stays unset, because tests use it to detect a hosted run.
        "CI": "true",
        "CI_ENV": str(ENVIRONMENT),
        "RUNNER_TEMP": str(scratch),
        "TMPDIR": str(temporary or scratch),
        "GITHUB_WORKSPACE": str(checkout),
        **(extra_env or {}),
    }
    for key, value in environment.items():
        args += ["--env", f"{key}={value}"]
    return args + [
        "--workdir",
        str(checkout),
        identity,
        "nice",
        "-n",
        "19",
        "/bin/bash",
        "-ec",
        'export PATH="$CI_ENV/checks/bin:$PATH"; exec "$@"',
        "--",
        *command,
    ]


def cache_dir() -> Path:
    """Return the folder of the CI cache, which only the caller may change."""
    # Local disk, not the home directory: a networked home has a small quota,
    # and its NFSv4 ACLs make the lanes' permission-preserving copies fail.
    default = LOCAL_CACHE_ROOT / f"depositarai-ci-cache-{os.getuid()}"
    path = Path(os.environ.get("CI_IMAGE_CACHE") or default).absolute()
    if not os.path.lexists(path):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = path.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.getuid()
        or metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    ):
        raise ValueError(
            f"the CI cache {path} must be a real folder that belongs to you "
            "and that nobody else can write to; rename it, so that the next "
            "run creates a new one, or set CI_IMAGE_CACHE to another folder"
        )
    return path.resolve()


def main(argv: list[str]) -> int:
    opts = arguments(argv)
    try:
        image_tag = tag(ROOT)
        if opts.action == "keys":
            print(f"image_key={image_key(ROOT)}")
        else:
            print(image_tag if opts.action == "tag" else build(image_tag))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"ci-image.sh: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
