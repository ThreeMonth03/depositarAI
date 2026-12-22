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
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.ci import ci_cache, registry

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = Path("deploy/docker/ci/Dockerfile")
TOOLS = Path("scripts/ci/tools.env")
OS_PACKAGES = Path("scripts/ci/os-packages/noble.packages")
DOCKERIGNORE = DOCKERFILE.with_suffix(".dockerignore")
BOOTSTRAP = Path("scripts/ci/ci-image-env.sh")
BOOTSTRAP_INVENTORY = BOOTSTRAP.with_name("ci_image_inventory.py")
ENVIRONMENT = Path("/opt/ci-env")
HOSTED_WORKSPACE = Path("/__w/depositarAI/depositarAI")
HOSTED_TEMP = "/__w/_temp"
PROVISION_SOURCE = Path("/opt/ci-provision-source")
PROVISION_CHECK = ROOT / "scripts/ci/ci-image-provision-check.sh"
LOCAL_CACHE_ROOT = Path("/var/tmp")
SOCKET = Path("/var/run/docker.sock")
CI_SLICE = "depositarai-ci.slice"
LOCKS = (
    Path("dependencies/uv.lock"),
    Path("dependencies/pyproject.toml"),
    Path("pyproject.toml"),
    Path("scripts/ci/jscpd/package-lock.json"),
    Path("scripts/ci/jscpd/package.json"),
    Path("web/package-lock.json"),
    Path("web/package.json"),
)
ENVIRONMENT_INPUTS = (
    *LOCKS,
    TOOLS,
    Path("scripts/ci/install-checkout-tests.sh"),
    Path("scripts/ci/install-npm.sh"),
    Path("scripts/ci/install-python-profile.sh"),
    Path("scripts/ci/install_python_profile.py"),
    Path("scripts/ci/python-profiles.json"),
    Path("scripts/ci/fetch-k3s-schemas.sh"),
    Path("scripts/ci/fetch-observability-fixtures.sh"),
    Path("scripts/ci/install-common.sh"),
)
SITE_LANES = {
    f"private-website-{suffix}"
    for suffix in (
        "fixture",
        "oss-policy-common",
        "oss-policy",
        "oss-policy-native",
        "oss-policy-runtime",
        "oss-gateway",
        "oss-gateway-b",
        "browser",
    )
}
CONTAINER_LANES = SITE_LANES | {
    "core-api",
    "core-host-runtime-docker",
}
OFFLINE_LANES = {
    "chart-config",
    "container-image-security",
    "contribution",
    "catalog-compose",
    "core-host-contracts",
    "core-host-runtime",
    "core-host-tests",
    "core-shell",
    "core-source",
    "core-syntax",
    "core-unit",
    "docs",
    "duplication",
    "image-policy",
    "inventory",
    "k3s-lint",
    "k3s-offline",
    "lint",
    "network-probe",
    "observability-offline",
    "private-website",
    "publish",
    "python-audit",
    "python-coverage",
    "validate",
    "web-static",
}
NETWORK_PROBE_TARGET = "/opt/ci-image-probe.py"
SCAN_LANE = re.compile(r"scan-[a-z0-9]+(?:-[a-z0-9]+)*")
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
        for path in (root / "scripts/ci").glob("install-*.sh")
    )
    return files_digest(
        root, (DOCKERFILE, DOCKERIGNORE, TOOLS, OS_PACKAGES, *installers)
    )


def tag(root: Path) -> str:
    return "depositarai-ci:" + image_key(root)


def container_lane(lane: str) -> bool:
    return lane in CONTAINER_LANES or bool(SCAN_LANE.fullmatch(lane))


def arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="ci-image.sh",
        description="Build and use the pinned Linux amd64 CI environment.",
        epilog=(
            "CI_IMAGE_CHECKOUT selects the source checkout. "
            "CI_IMAGE_CACHE selects the lock cache "
            "(default: a private directory under /var/tmp). "
            "CI_IMAGE_RUNNER_DIR selects bind-mounted scratch for check files "
            "and paths passed to the Docker daemon. "
            "CI_IMAGE_TMPDIR selects a separate short bind path for TMPDIR. "
            "CI_IMAGE_DISK_TMP=1 also mounts it at /tmp."
        ),
    )
    children = parser.add_subparsers(dest="action", required=True)
    children.add_parser("keys", help="print CI image and cache keys")
    children.add_parser("tag", help="print the content-derived image tag")
    children.add_parser("build", help="build the image if its tag is absent")
    children.add_parser(
        "env", help="build or reuse the frozen lock environment"
    )
    runner = children.add_parser("run", help="run a check in the frozen image")
    runner.add_argument("lane")
    prefix, separator, command = split_command(argv)
    opts = parser.parse_args(prefix)
    if separator and (opts.action != "run" or not command):
        parser.error("-- COMMAND is available only with run")
    opts.command = command
    if opts.action == "run":
        if opts.lane not in OFFLINE_LANES and not container_lane(opts.lane):
            runner.error(f"unknown lane {opts.lane!r}")
        if opts.lane == "network-probe" and opts.command:
            runner.error("network-probe takes no command")
    return opts


def split_command(argv: list[str]) -> tuple[list[str], bool, list[str]]:
    if "--" not in argv:
        return argv, False, []
    separator = argv.index("--")
    return argv[:separator], True, argv[separator + 1 :]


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


def checkout_mount(
    checkout: Path, *, readonly: bool, scratch: Path | None = None
) -> list[str]:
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
        raise ValueError("CI_IMAGE_CHECKOUT must be the Git checkout root")
    # A snapshot inside scratch already has a writable parent bind.
    args = []
    if readonly or scratch is None or not checkout.is_relative_to(scratch):
        args += mount(checkout, checkout, readonly=readonly)
    if not common_dir.is_relative_to(checkout):
        args += mount(common_dir, common_dir, readonly=True)
    if not (
        git_dir.is_relative_to(common_dir) or git_dir.is_relative_to(checkout)
    ):
        args += mount(git_dir, git_dir, readonly=True)
    return args


def environment_key(checkout: Path) -> str:
    """Key the lock environment by its source inputs and CI image recipe."""
    key = files_digest(checkout, ENVIRONMENT_INPUTS)
    recipe = files_digest(checkout, (BOOTSTRAP, BOOTSTRAP_INVENTORY))
    return f"{key}-{image_key(ROOT)}-{recipe}"


def complete(destination: Path) -> bool:
    return (destination / "inventory.json").is_file()


def download_cache(cache: Path) -> Path:
    location = os.environ.get("CI_IMAGE_DOWNLOAD_CACHE")
    path = Path(location).resolve() if location else cache / "downloads"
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
        (source / "scripts/ci/jscpd").mkdir(parents=True)
        (source / "web").mkdir()
        (source / "search").mkdir()
        for path in (
            BOOTSTRAP,
            BOOTSTRAP_INVENTORY,
            "pyproject.toml",
            "README.md",
        ):
            shutil.copyfile(checkout / path, source / path)
        for project in ("scripts/ci/jscpd", "web"):
            (source / project / "package.json").write_text("{}\n")
        installer = checkout / "tests/ci/fixtures/ci-lock-installer.sh"
        for name in (
            "install-python-profile",
            "install-checkout-tests",
            "install-npm",
            "fetch-k3s-schemas",
            "fetch-observability-fixtures",
        ):
            shutil.copyfile(installer, source / "scripts/ci" / f"{name}.sh")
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


def bootstrap(
    checkout: Path, cache: Path, identity: str, *, verify_hosted: bool = False
) -> Path:
    with provisioned_environment(
        checkout, cache, identity, verify_hosted=verify_hosted
    ) as destination:
        ci_cache.evict(destination)
        return destination


def default_command(checkout: Path, lane: str) -> list[str]:
    if lane == "network-probe":
        return ["python3", "-I", "-B", NETWORK_PROBE_TARGET]
    entry = checkout / "scripts/ci/ci.sh"
    if entry.is_file():
        return ["/bin/bash", str(entry), lane]
    if lane == "core-unit":
        return ["make", "test"]
    raise ValueError(f"no CI job entry point for {lane}; pass -- COMMAND")


def python_group(lane: str) -> str:
    return {
        "docs": "docs",
        "lint": "lint",
        "python-audit": "audit",
        "python-coverage": "coverage-report",
    }.get(lane, "checkout")


def run_command(
    checkout: Path,
    destination: Path,
    scratch: Path,
    identity: str,
    lane: str,
    command: list[str],
    temporary: Path | None = None,
    *,
    disk_tmp: bool = False,
    offline: bool = False,
    profile: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> list[str]:
    container = not offline and container_lane(lane)
    temporary_at_tmp = temporary if disk_tmp else None
    if lane == "core-unit" and temporary_at_tmp is None:
        # The model-volume tests exercise the real disk admission for /tmp.
        temporary_at_tmp = scratch / "core-unit-tmp"
        temporary_at_tmp.mkdir(mode=0o700, exist_ok=True)
    args = docker_run(
        "host" if container else "none",
        socket=SOCKET if container else None,
        temporary_at_tmp=temporary_at_tmp,
    )
    args += checkout_mount(checkout, readonly=False, scratch=scratch)
    args += mount(destination, ENVIRONMENT, readonly=True)
    args += mount(scratch, scratch)
    temporary = temporary or scratch
    if not temporary.is_relative_to(scratch):
        args += mount(temporary, temporary)
    if lane == "network-probe":
        script = ROOT / "scripts/ci/ci_image_probe.py"
        # Mount setup can create a root-owned target in a host-backed parent.
        args += mount(script, Path(NETWORK_PROBE_TARGET), readonly=True)
    if lane == "duplication":
        modules = checkout / "scripts/ci/jscpd/node_modules"
        modules.mkdir(exist_ok=True)
        args += mount(
            destination / "npm/jscpd/node_modules", modules, readonly=True
        )
    environment = {
        "CI_ENV": str(ENVIRONMENT),
        "CI_VENV": f"{ENVIRONMENT}/{profile or python_group(lane)}",
        "RUNNER_TEMP": str(scratch),
        "TMPDIR": str(temporary),
        "GITHUB_WORKSPACE": str(checkout),
        "GITLEAKS_BINARY": "/usr/local/bin/gitleaks",
        "SHELLCHECK_BINARY": f"{ENVIRONMENT}/lint/bin/shellcheck",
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
        'export PATH="$CI_VENV/bin:$PATH"; exec "$@"',
        "--",
        *command,
    ]


def run(
    checkout: Path, cache: Path, identity: str, lane: str, command: list[str]
) -> int:
    if not command:
        command = default_command(checkout, lane)
    destination = cache / environment_key(checkout)
    if not cache.is_dir():
        raise ValueError("lock environment is absent; run ci-image.sh env")
    temp_request = os.environ.get("CI_IMAGE_TMPDIR")
    temporary = (
        Path(temp_request).resolve(strict=True) if temp_request else None
    )
    if temporary is not None and not temporary.is_dir():
        raise ValueError("CI_IMAGE_TMPDIR must be a directory")
    disk_tmp = os.environ.get("CI_IMAGE_DISK_TMP") == "1"
    if disk_tmp and temporary is None:
        raise ValueError("CI_IMAGE_DISK_TMP requires CI_IMAGE_TMPDIR")
    requested = os.environ.get("CI_IMAGE_RUNNER_DIR")
    with ExitStack() as resources:
        resources.enter_context(
            ci_cache.file_lock(destination.with_suffix(".lock"), fcntl.LOCK_SH)
        )
        if not complete(destination):
            raise ValueError("lock environment is absent; run ci-image.sh env")
        scratch = Path(
            requested
            or resources.enter_context(
                TemporaryDirectory(prefix="run-", dir=cache)
            )
        ).resolve(strict=True)
        if not scratch.is_dir():
            raise ValueError("CI_IMAGE_RUNNER_DIR must be a directory")
        resources.callback(ci_cache.mark_used, destination)
        status = subprocess.call(
            run_command(
                checkout,
                destination,
                scratch,
                identity,
                lane,
                command,
                temporary,
                disk_tmp=disk_tmp,
            )
        )
        if status == 0:
            ci_cache.evict(destination)
        return status


def cache_dir() -> Path:
    configured = os.environ.get("CI_IMAGE_CACHE")
    if configured:
        return Path(configured).resolve()
    # Local disk, not the home directory: a networked home has a small quota,
    # and its NFSv4 ACLs make the lanes' permission-preserving copies fail.
    path = LOCAL_CACHE_ROOT / f"depositarai-ci-cache-{os.getuid()}"
    path.mkdir(mode=0o700, exist_ok=True)
    metadata = path.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != os.getuid()
        or metadata.st_mode & 0o077
    ):
        raise ValueError(
            f"{path} must be a private directory owned by this user"
        )
    return path


def main(argv: list[str]) -> int:
    opts = arguments(argv)
    try:
        image_tag = tag(ROOT)
        if opts.action == "keys":
            print(f"image_key={image_key(ROOT)}")
            print(f"environment_key={environment_key(ROOT)}")
            return 0
        if opts.action == "tag":
            print(image_tag)
            return 0
        if opts.action == "build":
            print(build(image_tag))
            return 0
        identity = require_image(image_tag)
        checkout = Path(os.environ.get("CI_IMAGE_CHECKOUT", ROOT)).resolve()
        cache = cache_dir()
        if opts.action == "env":
            print(bootstrap(checkout, cache, identity))
            return 0
        return run(checkout, cache, identity, opts.lane, opts.command)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"ci-image.sh: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
