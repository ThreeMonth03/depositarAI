"""Check the local filesystems of a single-machine installation."""

import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from depositarai.operations.shared.bounded_io import bounded_io

from .refresh import status

K3S = Path("/var/lib/rancher/k3s")
REFRESH_STATUS = status.STATUS_FILE.parent
VOLUMES = ("models", "catalog", "cache", "dictionary", "index", "sessions")
VOLUMES += ("quota",)
MOUNTS = Path("/proc/self/mountinfo")
TIMEOUT = 2
# Only known local filesystems. In particular, never try an automount,
# a network filesystem or a FUSE driver, even for a stat.
LOCAL = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "f2fs", "tmpfs"}


@dataclass(frozen=True)
class Mount:
    path: Path
    number: str
    device: str
    kind: str


def _mounts() -> dict[Path, Mount]:
    """Read kernel mount names without resolving any path on disk."""
    mounts = {}
    for row in MOUNTS.read_bytes().splitlines():
        fields, _, tail = row.partition(b" - ")
        number, _, device, _, name, *_ = fields.split()
        raw = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), name)
        path = Path(os.fsdecode(raw))
        kind = os.fsdecode(tail.split()[0])
        if path in mounts:
            # A stacked mount can hide the earlier one.
            kind = ""
        mounts[path] = Mount(path, number.decode(), device.decode(), kind)
    return mounts


def _local(path: Path, mounts: dict[Path, Mount]) -> Mount:
    """Refuse a non-local ancestor before touching a nested mount."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError
    owner = mounts[Path("/")]
    for parent in (*reversed(path.parents), path):
        if parent in mounts:
            owner = mounts[parent]
            if owner.kind not in LOCAL:
                raise ValueError
    return owner


@contextmanager
def _directory(path: Path, point: Mount) -> Iterator[int]:
    # Never follow a substituted symlink. Check the mount again through
    # the open descriptor in case it changed since we read mountinfo.
    flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = Path(f"/proc/self/fdinfo/{fd}").read_text()
        if f"mnt_id:\t{point.number}" not in info.splitlines():
            raise ValueError
        yield fd
    finally:
        os.close(fd)


def read_capacity(point: Mount) -> list[int]:
    # Stop at the mount point, even if the actual site folder is private.
    with _directory(point.path, point) as fd:
        fs = os.fstatvfs(fd)
    return [fs.f_blocks, fs.f_bavail, fs.f_files, fs.f_favail]


def measure(point: Mount) -> list[str]:
    """Count reserved blocks as used, as in the image filesystem alarm."""
    blocks, free, files, slots = bounded_io(
        lambda: read_capacity(point), timeout=TIMEOUT
    )
    if blocks <= 0 or not 0 <= free <= blocks or not 0 <= slots <= files:
        raise ValueError
    short = []
    if free * 5 <= blocks:
        short.append("blocks")
    if files and slots * 5 <= files:
        short.append("inodes")
    return short


def _paths(root: Path) -> dict[str, Path]:
    return {
        "site": root,
        "k3s": K3S / "server/db",
        "images": K3S / "agent/containerd",
        "status": REFRESH_STATUS,
        **{name: root / name for name in (*VOLUMES, "build", "private")},
    }


def check(folder: str) -> str:
    """Return only fixed labels and reasons, never paths or mount sources."""
    root = Path(folder)
    if not root.is_absolute() or ".." in root.parts:
        return "disk_config"
    mounts = _mounts()
    seen = set()
    problems = []
    for name, path in _paths(root).items():
        try:
            point = _local(path, mounts)
            if point.device in seen:
                continue
            seen.add(point.device)
            reasons = measure(point)
        except TimeoutError:
            reasons = ["timeout"]
        except (OSError, ValueError):
            reasons = ["unavailable"]
        problems.extend(f"disk_{name}_{reason}" for reason in reasons)
    return ",".join(problems) or "ok"


def _database_sizes() -> dict[str, int]:
    folder = K3S / "server/db"
    mounts = _mounts()
    sizes = {}
    with _directory(folder, _local(folder, mounts)) as fd:
        for name in ("state.db", "state.db-wal", "state.db-journal"):
            if folder / name in mounts:
                continue
            try:
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISREG(info.st_mode) and os.access(
                    name, os.R_OK, dir_fd=fd, follow_symlinks=False
                ):
                    sizes[name] = info.st_size
            except OSError:
                continue
    return sizes if "state.db" in sizes else {}


def database_sizes() -> dict[str, int]:
    """Return sizes in bytes only when the account can read the database."""
    try:
        return bounded_io(_database_sizes, timeout=TIMEOUT)
    except (OSError, ValueError):
        return {}
