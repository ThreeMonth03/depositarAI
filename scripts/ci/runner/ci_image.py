"""Build the pinned CI image and launch checks with a lock environment."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from scripts.ci.images import registry
from scripts.ci.runner import ci_cache

ROOT = Path(__file__).resolve().parents[3]
DOCKERFILE = Path("deploy/docker/ci/Dockerfile")
TOOLS = Path("scripts/ci/install/tools.env")
OS_PACKAGES = Path("scripts/ci/install/os-packages/noble.packages")
DOCKERIGNORE = DOCKERFILE.with_suffix(".dockerignore")
BOOTSTRAP = Path("scripts/ci/runner/ci-image-env.sh")
BOOTSTRAP_INVENTORY = BOOTSTRAP.with_name("ci_image_inventory.py")
ENVIRONMENT = Path("/opt/ci-env")
HOSTED_WORKSPACE = Path("/__w/depositarAI/depositarAI")
HOSTED_TEMP = "/__w/_temp"
PROVISION_SOURCE = Path("/opt/ci-provision-source")
PROVISION_CHECK = ROOT / "scripts/ci/runner/ci-image-provision-check.sh"
LOCAL_CACHE_ROOT = Path("/var/tmp")
SOCKET = Path("/var/run/docker.sock")
CI_SLICE = "depositarai-ci.slice"
PYPROJECT = Path("pyproject.toml")
LOCKS = (
    Path("dependencies/uv.lock"),
    Path("dependencies/pyproject.toml"),
    PYPROJECT,
    Path("scripts/ci/source/jscpd/package-lock.json"),
    Path("scripts/ci/source/jscpd/package.json"),
    Path("web/package-lock.json"),
    Path("web/package.json"),
)
ENVIRONMENT_INPUTS = (
    *LOCKS,
    TOOLS,
    Path("scripts/ci/install/install-checkout-tests.sh"),
    Path("scripts/ci/install/install-npm.sh"),
    Path("scripts/ci/install/install-python-profile.sh"),
    Path("scripts/ci/install/install_python_profile.py"),
    Path("scripts/ci/install/python-profiles.json"),
    Path("scripts/ci/install/install-tool.sh"),
    Path("scripts/ci/install/install-common.sh"),
)
# An install reads only these tables. The others set up tools such as pytest.
INSTALL_TABLES = re.compile(
    rb"\[+(build-system|project|tool\.setuptools)[.\]]"
)
FIXTURE_TOOLS = ENVIRONMENT / "fixtures/observability"
NETWORK_PROBE_TARGET = "/opt/ci-image-probe.py"
NETWORK_PROBE = ["python3", "-I", "-B", NETWORK_PROBE_TARGET]
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}")


def install_settings(pyproject: bytes) -> bytes:
    """Keep the tables that can change what an install contains."""
    tables = re.split(rb"(?m)^(?=\[)", pyproject)
    return b"".join(filter(INSTALL_TABLES.match, tables))


def files_digest(root: Path, files: tuple[Path, ...]) -> str:
    """Hash sorted relative paths and contents with unambiguous boundaries."""
    digest = hashlib.sha256()
    for relative in sorted(files):
        content = (root / relative).read_bytes()
        if relative == PYPROJECT:
            content = install_settings(content)
        digest.update(relative.as_posix().encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(content).digest())
    return digest.hexdigest()


def image_key(root: Path) -> str:
    installers = tuple(
        path.relative_to(root)
        for path in root.glob("scripts/ci/install/install-*.sh")
    )
    return files_digest(
        root, (DOCKERFILE, DOCKERIGNORE, TOOLS, OS_PACKAGES, *installers)
    )


def tag(root: Path) -> str:
    return "depositarai-ci:" + image_key(root)


def arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ci-image.sh",
        description="Build and use the pinned Linux amd64 CI environment.",
        epilog=(
            "Run checks with make ci-dev. "
            "CI_IMAGE_CACHE selects the lock cache "
            "(default: a private directory under /var/tmp)."
        ),
    )
    children = parser.add_subparsers(dest="action", required=True)
    children.add_parser("keys", help="print CI image and cache keys")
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
    hosted_provision: bool = False,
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
        "--tmpfs",
        "/opt/ci-runtime:rw,nosuid,nodev,mode=1777",
        "--network",
        network,
        "--runtime",
        "runc",
        "--user",
        "0" if hosted_provision else f"{user}:{os.getgid()}",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--env",
        "HOME=/tmp",
        "--env",
        "PIP_CONFIG_FILE=/dev/null",
        "--env",
        "PIP_DISABLE_PIP_VERSION_CHECK=1",
        "--env",
        "UV_PYTHON_DOWNLOADS=never",
    ]
    if hosted_provision:
        args += ["--cap-add", "CHOWN"]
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


def environment_key(checkout: Path) -> str:
    """Key the lock environment by its source inputs and CI image recipe."""
    key = files_digest(checkout, ENVIRONMENT_INPUTS)
    recipe = files_digest(checkout, (BOOTSTRAP, BOOTSTRAP_INVENTORY))
    return f"{key}-{image_key(ROOT)}-{recipe}"


def complete(destination: Path) -> bool:
    return (destination / "inventory.json").is_file()


def download_cache(cache: Path) -> Path:
    path = cache / "downloads"
    for directory in ("pip", "npm", "uv"):
        (path / directory).mkdir(parents=True, exist_ok=True)
    return path


def freeze(directory: Path) -> None:
    # Keep symlink targets untouched. The final bind is also read-only.
    for root, directories, files in os.walk(directory, topdown=False):
        for name in directories + files:
            entry = Path(root) / name
            if not entry.is_symlink():
                entry.chmod(entry.stat().st_mode & ~0o222)
    directory.chmod(0o555)


def provision(
    checkout: Path,
    destination: Path | None,
    identity: str,
    *,
    cache_hit: bool,
    downloads: Path | None = None,
) -> None:
    probe = Path("/opt/ci-provision-check.sh")
    # Real installs write to the host cache as its owner. Only fixture runs
    # use root, and all their writable mounts are private to the container.
    hosted = downloads is None
    source = PROVISION_SOURCE if hosted else HOSTED_WORKSPACE
    command = [
        *docker_run("none" if hosted else "bridge", hosted_provision=hosted),
        *mount(checkout, source, readonly=True),
        *mount(PROVISION_CHECK, probe, readonly=True),
    ]
    if destination is None:
        command += ["--tmpfs", f"{ENVIRONMENT}:rw,nosuid,nodev,exec,mode=0755"]
    else:
        command += mount(destination, ENVIRONMENT, readonly=cache_hit)
    if downloads is not None:
        command += git_mounts(checkout)
        command += mount(downloads, Path("/opt/ci-downloads"))
    elif not cache_hit:
        command += ["--tmpfs", "/opt/ci-downloads:rw,nosuid,nodev,mode=1777"]
    command += [
        "--tmpfs",
        "/__w:rw,nosuid,nodev,mode=0755"
        if hosted
        else f"{HOSTED_TEMP}:rw,nosuid,nodev,mode=1777",
        "--workdir",
        "/" if hosted else str(HOSTED_WORKSPACE),
    ]
    command_files = f"{HOSTED_TEMP}/_runner_file_commands"
    environment = {
        "GITHUB_WORKSPACE": str(HOSTED_WORKSPACE),
        "CI_ENV": str(ENVIRONMENT),
        "GITHUB_ACTIONS": "true",
        "CI": "true",
        "RUNNER_TEMP": HOSTED_TEMP,
        "GITHUB_ENV": f"{command_files}/set_env",
        "GITHUB_PATH": f"{command_files}/add_path",
        "ENV_CACHE_HIT": "true" if cache_hit else "",
    }
    for key, value in environment.items():
        command += ["--env", f"{key}={value}"]
    command += [identity, "nice", "-n", "19", "bash", str(probe)]
    if hosted:
        command.append(str(source))
    subprocess.run(command, check=True, stdout=sys.stderr)


def probe_cache_miss(checkout: Path, cache: Path, identity: str) -> None:
    # On a warm run, substitute the downloads and package installs so the
    # real provisioner and inventory writer can run again offline.
    with TemporaryDirectory(prefix=".probe-", dir=cache) as temporary:
        source = Path(temporary) / "source"
        for folder in (
            "scripts/ci/source/jscpd",
            "scripts/ci/runner",
            "scripts/ci/install",
        ):
            (source / folder).mkdir(parents=True, exist_ok=True)
        (source / "web").mkdir()
        (source / "src").mkdir()
        for path in (
            BOOTSTRAP,
            BOOTSTRAP_INVENTORY,
            "pyproject.toml",
            "README.md",
        ):
            shutil.copyfile(checkout / path, source / path)
        for project in ("scripts/ci/source/jscpd", "web"):
            (source / project / "package.json").write_text("{}\n")
        installer = checkout / "tests/ci/fixtures/ci-lock-installer.sh"
        for name in (
            "install-python-profile",
            "install-checkout-tests",
            "install-npm",
            "install-tool",
        ):
            target = source / "scripts/ci/install" / f"{name}.sh"
            shutil.copyfile(installer, target)
        subprocess.run(
            ["git", "init", "--quiet", "--template=", str(source)], check=True
        )
        provision(source, None, identity, cache_hit=False)


def provision_environment(
    checkout: Path, cache: Path, destination: Path, identity: str
) -> None:
    if not complete(destination):
        if destination.exists():
            raise ValueError(
                "incomplete lock environment at " + str(destination)
            )
        with TemporaryDirectory(prefix=".build-", dir=cache) as temporary:
            # Freeze before publishing. Rename within the same parent so
            # the kernel need not change the read-only directory's "..".
            pending = Path(temporary)
            provision(
                checkout,
                pending,
                identity,
                cache_hit=False,
                downloads=download_cache(cache),
            )
            if not complete(pending):
                raise ValueError(
                    "lock environment did not produce its inventory"
                )
            freeze(pending)
            pending.rename(destination)


@contextmanager
def provisioned_environment(
    checkout: Path, cache: Path, identity: str, *, verify_hosted: bool = False
) -> Iterator[Path]:
    """Keep the environment locked from provisioning through its last use."""
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = cache / environment_key(checkout)
    if verify_hosted:
        probe_cache_miss(checkout, cache, identity)
    for mode in (fcntl.LOCK_SH, fcntl.LOCK_EX):
        with ci_cache.file_lock(destination.with_suffix(".lock"), mode):
            if mode == fcntl.LOCK_EX:
                provision_environment(checkout, cache, destination, identity)
            elif not complete(destination):
                continue
            if verify_hosted:
                provision(checkout, destination, identity, cache_hit=True)
            try:
                yield destination
            finally:
                ci_cache.mark_used(destination)
            return


# These commands find the npm packages of the environment in the checkout.
NPM_PROJECTS = {"duplication": "scripts/ci/source/jscpd", "web-specs": "web"}
PYTHON_GROUPS = {
    "docs": "docs",
    "lint": "lint",
    "python-audit": "audit",
    "python-coverage": "coverage-report",
}


def run_command(
    checkout: Path,
    destination: Path,
    scratch: Path,
    identity: str,
    lane: str,
    command: list[str],
    temporary: Path | None = None,
    *,
    socket: Path | None = None,
    profile: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> list[str]:
    args = docker_run(
        "host" if socket else "none",
        socket=socket,
        temporary_at_tmp=temporary,
    )
    args += checkout_mount(checkout, readonly=False, scratch=scratch)
    args += mount(destination, ENVIRONMENT, readonly=True)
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
        locked = destination / "npm" / modules.parent.name / "node_modules"
        args += mount(locked, modules, readonly=True)
    if temporary:
        make_targets(args, temporary)
    group = profile or PYTHON_GROUPS.get(lane, "checkout")
    environment = {
        # Tools such as Prettier change their output for CI. GITHUB_ACTIONS
        # stays unset, because tests use it to detect a hosted run.
        "CI": "true",
        "CI_ENV": str(ENVIRONMENT),
        "CI_VENV": f"{ENVIRONMENT}/{group}",
        "RUNNER_TEMP": str(scratch),
        "TMPDIR": str(temporary or scratch),
        "GITHUB_WORKSPACE": str(checkout),
        "GITLEAKS_BINARY": "/usr/local/bin/gitleaks",
        "K3S_STAGING_SCHEMAS": f"{ENVIRONMENT}/fixtures/k3s-staging-schemas",
        "OBSERVABILITY_FIXTURE_MMDB": f"{FIXTURE_TOOLS}/country.mmdb",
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
        'ln -s -- "$GITHUB_WORKSPACE" /opt/ci-runtime/source; '
        f'export PATH="{FIXTURE_TOOLS}:$CI_VENV/bin:$PATH"; exec "$@"',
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
            print(f"environment_key={environment_key(ROOT)}")
        else:
            print(image_tag if opts.action == "tag" else build(image_tag))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"ci-image.sh: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
