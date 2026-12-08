"""Publish private TLS generations and wait for graceful Nginx reloads."""

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
from secrets import token_hex
import shutil
from uuid import uuid4

from search.operations.deployment import tls
from search.operations.shared import private_io


CURRENT = "current"
GENERATION = re.compile(r"generation-[0-9a-f]{32}")
NGINX = "/usr/sbin/nginx"
APISIX = "/usr/local/openresty/nginx/sbin/nginx"

# The Nginx master can acknowledge HUP while keeping the old workers if it
# cannot apply the configuration. Wait for a new serving worker to appear.
RELOAD = r"""
set -eu
master=$(cat "$1")
shift
workers() {
    for pid in $(cat "/proc/$master/task/$master/children"); do
        title=$(tr '\000' ' ' < "/proc/$pid/cmdline" 2>/dev/null) || continue
        case "$title" in
            'nginx: worker process '*) printf '%s\n' "$pid" ;;
        esac
    done
}
old=$(workers)
test -n "$old"
"$@" -t
kill -HUP "$master"
for attempt in $(seq 1 60); do
    for pid in $(workers); do
        case " $(echo "$old" | tr '\n' ' ') " in
            *" $pid "*) ;;
            *) exit 0 ;;
        esac
    done
    sleep 0.1
done
exit 1
"""


def nginx_reload(command, container, *, config=None, apisix=False):
    if apisix:
        args = [
            "/usr/local/apisix/logs/nginx.pid",
            APISIX,
            "-p",
            "/usr/local/apisix/",
            "-c",
            "conf/nginx.conf",
        ]
    else:
        args = ["/tmp/nginx.pid", NGINX, "-c", config]
    command(["exec", container, "/bin/sh", "-c", RELOAD, "reload", *args])


def _require(condition, code="tls_generation_invalid"):
    if not condition:
        raise tls.RotationError(code)


@contextmanager
def directory_fd(path):
    fd = private_io.open_directory(path)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def lock(root):
    """Serialize activation and verify the directory that owns the selector."""
    with directory_fd(root) as parent:
        fd = os.open(
            ".tls-reload.lock",
            os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
            dir_fd=parent,
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            private_io.verify_directory(parent, root)
            yield
        finally:
            os.close(fd)


def current(root):
    """Resolve only a managed, private generation immediately below root."""
    target = (root / CURRENT).readlink()
    name = target.name
    _require(GENERATION.fullmatch(name) and target == Path(name))
    with directory_fd(root / name):
        return root / name


def select(root, generation):
    """Atomically publish a complete cert/key/config set with one rename."""
    _require(
        generation.parent == root and GENERATION.fullmatch(generation.name)
    )
    with directory_fd(root) as fd:
        temporary = ".selector-" + token_hex(16)
        os.symlink(generation.name, temporary, dir_fd=fd)
        try:
            os.replace(temporary, CURRENT, src_dir_fd=fd, dst_dir_fd=fd)
        finally:
            try:
                os.unlink(temporary, dir_fd=fd)
            except FileNotFoundError:
                pass
        os.fsync(fd)


def stage(root, files):
    """Copy named files into an unpublished private generation."""
    generation = root / ("generation-" + uuid4().hex)
    generation.mkdir(mode=0o700)
    try:
        with directory_fd(generation) as dest:
            for name, source in files.items():
                if isinstance(source, bytes):
                    raw = source
                else:
                    with directory_fd(source.parent) as origin:
                        raw = private_io.read_file(
                            origin,
                            source.name,
                            mode=0o600,
                            max_bytes=tls.CERT_LIMIT,
                        )
                private_io.write_file(
                    dest, name, raw, max_bytes=tls.CERT_LIMIT
                )
    except BaseException:
        shutil.rmtree(generation)
        raise
    return generation


def write(root, name, data):
    with directory_fd(root) as fd:
        private_io.write_file(
            fd, name, data, replace=True, max_bytes=tls.CERT_LIMIT
        )


def activate(apply, restore, reload, probe=lambda: None):
    """Roll back the selection and verify the old serving configuration."""
    try:
        apply()
        reload()
        probe()
    except BaseException as failure:
        try:
            restore()
            reload()
            probe()
        except Exception:
            raise tls.RotationError("tls_rollback_failed") from None
        if not isinstance(failure, Exception):
            raise
        raise tls.RotationError("tls_reload_failed") from None


def activate_generation(root, old, new, reload, *, probe=lambda: None):
    activate(
        lambda: select(root, new),
        lambda: select(root, old),
        reload,
        probe,
    )


def native_pins(root, role, *serials):
    content = tls.managed_peer_pins(*serials)
    write(root / role, tls.PEER_PINS, content.encode("ascii"))


def native_files(directory, role):
    return {name: directory / name for name in tls.generation_files(role)}


def validate_native(generation, ca, role):
    tls.require_same_ca(ca, generation / tls.CA_CERT)
    usage = tls.NATIVE_PEERS[role]
    tls.validate_leaf(
        generation / (role + ".pem"),
        generation / (role + ".key"),
        ca,
        "peer" if usage == "peer" else "ssl" + usage,
        hostname=role,
    )


def initialize_native(directory, seed):
    """Use an issued native generation as a stable, per-role mount root."""
    with tls._new_directory(directory):
        # The base material stays immutable for existing entry/release seals.
        for name in tls.generation_files(*tls.NATIVE_PEERS):
            with directory_fd(seed) as fd:
                data = private_io.read_file(
                    fd, name, mode=0o600, max_bytes=tls.CERT_LIMIT
                )
            write(directory, name, data)
        for role in tls.NATIVE_PEERS:
            root = directory / role
            root.mkdir(mode=0o700)
            generation = stage(root, native_files(seed, role))
            validate_native(generation, directory / tls.CA_CERT, role)
            select(root, generation)
        native_pins(
            directory,
            "native-gateway",
            tls.certificate_serial(seed / "public-entry.pem"),
        )
        native_pins(
            directory,
            "public-entry",
            tls.certificate_serial(seed / "public-edge.pem"),
        )
        write(directory, tls.MANAGED_MARKER, b"1\n")


def _native_serial(generations, role):
    return tls.certificate_serial(generations[role] / (role + ".pem"))


def _pin_native(directory, generations, addition=None):
    for server, peer in (
        ("native-gateway", "public-entry"),
        ("public-entry", "public-edge"),
    ):
        serials = [_native_serial(generations, peer)]
        if addition is not None:
            serials.append(_native_serial(addition, peer))
        native_pins(directory, server, *serials)


def _select_native(directory, generations):
    for role, path in generations.items():
        select(directory / role, path)


def rotate_native(directory, candidate, reload, probe):
    """Rotate native leaves with both generations temporarily pinned."""
    _require(tls.is_managed(directory), "tls_reload_migration_required")
    with lock(directory):
        old = {role: current(directory / role) for role in tls.NATIVE_PEERS}
        new = {
            role: stage(directory / role, native_files(candidate, role))
            for role in tls.NATIVE_PEERS
        }
        for role, generation in new.items():
            validate_native(generation, directory / tls.CA_CERT, role)

        def transition(target):
            _select_native(directory, target)
            reload()
            probe()
            _pin_native(directory, target)
            reload()

        def apply():
            _pin_native(directory, old, addition=new)
            reload()
            transition(new)

        def restore():
            _pin_native(directory, old, addition=new)
            transition(old)

        activate(apply, restore, lambda: None, probe)
