"""Check the local filesystems of a single-machine installation."""

import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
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
    readonly: bool = False


def _mounts() -> dict[Path, Mount]:
    """Read kernel mount names without resolving any path on disk."""
    mounts = {}
    for row in MOUNTS.read_bytes().splitlines():
        fields, _, tail = row.partition(b" - ")
        number, _, device, _, name, options, *_ = fields.split()
        raw = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), name)
        path = Path(os.fsdecode(raw))
        kind = os.fsdecode(tail.split()[0])
        if path in mounts:
            # A stacked mount can hide the earlier one.
            kind = ""
        mounts[path] = Mount(
            path,
            number.decode(),
            device.decode(),
            kind,
            readonly=b"ro" in options.split(b","),
        )
    return mounts


def _local(path: Path, mounts: dict[Path, Mount]) -> Mount | None:
    """Refuse a non-local ancestor before touching a nested mount."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError
    owner = mounts[Path("/")]
    for parent in (*reversed(path.parents), path):
        if parent in mounts:
            owner = mounts[parent]
            if owner.kind in {
                "nfs",
                "nfs4",
                "cifs",
                "smb3",
                "autofs",
                "fuse.sshfs",
            }:
                return None
            if owner.kind not in LOCAL:
                raise ValueError
    return replace(owner, path=path)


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


def read_capacity(point: Mount) -> tuple[int, int, int, int, bool]:
    with _directory(point.path, point) as fd:
        fs = os.fstatvfs(fd)
    return (
        fs.f_blocks,
        fs.f_bavail,
        fs.f_files,
        fs.f_favail,
        bool(fs.f_flag & os.ST_RDONLY),
    )


def measure(point: Mount) -> list[str]:
    """Count reserved blocks as used, as in the image filesystem alarm."""
    blocks, free, files, slots, readonly = bounded_io(
        lambda: read_capacity(point), timeout=TIMEOUT
    )
    if blocks <= 0 or not 0 <= free <= blocks or not 0 <= slots <= files:
        raise ValueError
    if readonly or point.readonly:
        return ["readonly"]
    short = []
    if free * 5 <= blocks:
        short.append("blocks")
    if files and slots * 5 <= files:
        short.append("inodes")
    return short


def _paths(root: Path | None, volumes: dict[str, Path]) -> dict[str, Path]:
    paths = {}
    if root is not None:
        paths["site"] = root
    paths.update(
        k3s=K3S / "server/db",
        images=Path(
            os.environ.get("K3S_IMAGE_STORE", str(K3S / "agent/containerd"))
        ),
        status=REFRESH_STATUS,
    )
    if root is not None:
        paths.update(
            {name: root / name for name in (*VOLUMES, "build", "private")}
        )
    paths.update(volumes)
    return paths


def _required_mounts(paths: dict[str, Path]) -> set[Path]:
    # A directory left behind after unmounting looks like any other folder.
    setting = os.environ.get("DISK_MOUNTS", "")
    required = set()
    if setting:
        for number, item in enumerate(setting.split(":"), 1):
            path = Path(item)
            if not path.is_absolute() or ".." in path.parts:
                raise ValueError
            required.add(path)
            if path not in paths.values():
                paths[f"mount{number}"] = path
    return required


def _inspect(
    path: Path, mounts: dict[Path, Mount], required: set[Path], seen: set[str]
):
    if path in required and path not in mounts:
        raise ValueError
    point = _local(path, mounts)
    if point is None:
        return []
    reasons = measure(point)
    # Every folder needs a pinned read. Only space is shared.
    if point.device in seen:
        return [reason for reason in reasons if reason == "readonly"]
    seen.add(point.device)
    return reasons


def _problems(
    paths: dict[str, Path], mounts: dict[Path, Mount], required: set[Path]
):
    seen: set[str] = set()
    for name, path in paths.items():
        try:
            reasons = _inspect(path, mounts, required, seen)
        except TimeoutError:
            reasons = ["timeout"]
        except (KeyError, OSError, ValueError):
            if name == "site":
                yield "disk_config"
                return
            reasons = ["unavailable"]
        for reason in reasons:
            yield f"disk_{name}_{reason}"


def check(
    folder: str | None, *, volumes: dict[str, Path] | None = None
) -> str:
    """Return only fixed labels and reasons, never paths or mount sources."""
    if folder is None and not volumes:
        return "disk_config"
    root = Path(folder) if folder is not None else None
    paths = _paths(root, volumes or {})
    try:
        required = _required_mounts(paths)
        mounts = _mounts()
    except (IndexError, OSError, ValueError):
        return "disk_config"
    return ",".join(_problems(paths, mounts, required)) or "ok"
