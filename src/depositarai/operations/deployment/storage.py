"""Check the local filesystems of a single-machine installation."""

from __future__ import annotations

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
    # Only root may enter the folders of k3s.
    root_only: bool = False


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
            try:
                child = os.open(part, flags, dir_fd=fd)
            except PermissionError:
                if not point.root_only:
                    raise
                # The disk is the same here, if no other mount follows.
                break
            os.close(fd)
            fd = child
        info = Path(f"/proc/self/fdinfo/{fd}").read_text()
        if f"mnt_id:\t{point.number}" not in info.splitlines():
            raise ValueError
        yield fd
    finally:
        os.close(fd)


def read_capacity(point: Mount) -> tuple[int, int, int, int, bool] | None:
    try:
        with _directory(point.path, point) as fd:
            fs = os.fstatvfs(fd)
    except PermissionError:
        return None
    return (
        fs.f_blocks,
        fs.f_bavail,
        fs.f_files,
        fs.f_favail,
        bool(fs.f_flag & os.ST_RDONLY),
    )


def _pressure(name: str, free: int, total: int) -> list[str]:
    if not total:
        return []
    if free * 5 <= total:
        return [name]
    if free * 4 <= total:
        return [f"{name}_warning"]
    return []


def measure(point: Mount) -> list[str]:
    """Count reserved blocks as used, as the release guard does."""
    capacity = bounded_io(lambda: read_capacity(point), timeout=TIMEOUT)
    if capacity is None:
        return ["unavailable"]
    blocks, free, files, slots, readonly = capacity
    if blocks <= 0 or not 0 <= free <= blocks or not 0 <= slots <= files:
        raise ValueError
    if readonly or point.readonly:
        return ["readonly"]
    return _pressure("blocks", free, blocks) + _pressure(
        "inodes", slots, files
    )


def image_store():
    """Return the folder of the container images, which can be a mount."""
    return Path(
        os.environ.get("K3S_IMAGE_STORE", str(K3S / "agent/containerd"))
    )


def reachable_image_store():
    """Return a folder on the disk of the images that this user can measure.

    Only root may enter the folders of k3s. The folder above is on the same
    disk, unless another one is mounted here.
    """
    folder = image_store()
    while True:
        try:
            folder.stat()
        except PermissionError:
            folder = folder.resolve()
            if folder not in _mounts():
                folder = folder.parent
                continue
        except OSError:
            pass
        return folder


def _paths(root: Path | None, volumes: dict[str, Path]) -> dict[str, Path]:
    paths = {}
    if root is not None:
        paths["site"] = root
    paths.update(
        k3s=K3S / "server/db",
        images=image_store(),
        status=REFRESH_STATUS,
    )
    if root is not None:
        paths.update(
            {name: root / name for name in (*VOLUMES, "build", "private")}
        )
    paths.update(volumes)
    return paths


def _inspect(
    name: str,
    path: Path,
    mounts: dict[Path, Mount],
    seen: set[tuple[str, str]],
) -> list[str]:
    point = _local(path, mounts)
    if point is None:
        return ["unavailable"] if name == "images" else []
    point = replace(point, root_only=name in {"k3s", "images"})
    reasons = []
    for reason in measure(point):
        # A shared disk still needs the early warning for images.
        if reason.endswith("_warning") and name != "images":
            continue
        key = (point.device, reason)
        if reason == "readonly" or key not in seen:
            reasons.append(reason)
            seen.add(key)
    return reasons


def _problems(paths: dict[str, Path], mounts: dict[Path, Mount]):
    seen: set[tuple[str, str]] = set()
    for name, path in paths.items():
        try:
            reasons = _inspect(name, path, mounts, seen)
        except TimeoutError:
            reasons = ["timeout"]
        except (KeyError, OSError, ValueError):
            if name == "site":
                yield "disk_config"
                return
            reasons = ["unavailable"]
        for reason in reasons:
            yield f"disk_{name}_{reason}"


def cache_volume(refresh: Path | None):
    """The first installation could keep its cache outside the site."""
    return {"cache": refresh / "cache"} if refresh else {}


def check(
    folder: str | None, *, volumes: dict[str, Path] | None = None
) -> str:
    """Return only fixed labels and reasons, never paths or mount sources."""
    if folder is None and not volumes:
        return "disk_config"
    root = Path(folder) if folder is not None else None
    paths = _paths(root, volumes or {})
    try:
        mounts = _mounts()
    except (IndexError, OSError, ValueError):
        return "disk_config"
    return ",".join(_problems(paths, mounts)) or "ok"
