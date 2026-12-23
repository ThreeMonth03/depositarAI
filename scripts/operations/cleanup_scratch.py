"""Expire completed, regenerable runs under a private scratch root."""

from __future__ import annotations

import argparse
import logging
import os
import re
import stat
import sys
import time
from contextlib import contextmanager
from errno import EXDEV
from fcntl import LOCK_EX, LOCK_NB, flock
from logging.handlers import RotatingFileHandler
from pathlib import Path

MARKER = ".depositarai-scratch"
MARKER_FORMAT = re.compile(
    r"owner: \S[^\r\n]*\npurpose: \S[^\r\n]*\nregenerable: yes\n?"
)
RUN_NAME = re.compile(r"run-[a-zA-Z0-9][a-zA-Z0-9._-]*")
SCRATCH_DIRS = frozenset({"build-cache", "scan-cache", "test-fixtures"})
RETAINED_NAME = re.compile(
    r"(?:^|[^a-z0-9])"
    r"(?:data|evidence|receipts?|models?|index(?:es)?|indices|"
    r"catalog|bundles?|sealed)(?:$|[^a-z0-9])",
    re.IGNORECASE,
)
RETAINED_SUFFIXES = frozenset(
    {".gguf", ".safetensors", ".onnx", ".pt", ".pth", ".ckpt", ".faiss"}
)
DAY = 86400
LOG_MAX_BYTES = 1024 * 1024
DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW
ENTRY = os.O_PATH | os.O_NOFOLLOW
Filesystem = tuple[int, str]


@contextmanager
def opened(path, flags, *, dir_fd=None):
    fd = os.open(path, flags, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


def open_root(path: Path) -> int:
    """Resolve the explicit root without following any path component."""
    if path.anchor != "/" or len(path.parts) < 2 or ".." in path.parts:
        raise ValueError("scratch root must be an absolute directory below /")
    if {"sealed", ".depositarai-codex-probe"}.intersection(path.parts):
        raise ValueError("scratch root must be outside protected directories")
    fd = os.open("/", DIRECTORY)
    try:
        for part in path.parts[1:]:
            child = os.open(part, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise ValueError(
                "scratch root must be owned by the cleanup user "
                "and writable only by that user"
            )
    except (OSError, ValueError):
        os.close(fd)
        raise
    return fd


def filesystem(fd: int) -> Filesystem:
    # st_dev alone would let a bind mount of the same filesystem through.
    with Path(f"/proc/self/fdinfo/{fd}").open(encoding="ascii") as stream:
        for line in stream:
            if line.startswith("mnt_id:"):
                return os.fstat(fd).st_dev, line.split()[1]
    raise OSError("cannot identify the filesystem mount")


def require_mount(fd: int, expected: Filesystem) -> None:
    if filesystem(fd) != expected:
        raise OSError(EXDEV, "contains a mount boundary")


def eligible(run: int, mount: Filesystem, cutoff: float) -> bool:
    try:
        with opened(MARKER, ENTRY, dir_fd=run) as marker:
            info = os.fstat(marker)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_mtime >= cutoff
                or info.st_nlink != 1
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o022
            ):
                return False
            require_mount(marker, mount)
            # Reopen the pinned regular file, even if its name changed.
            with opened(f"/proc/self/fd/{marker}", os.O_RDONLY) as source:
                contents = os.read(source, 4097)
        return (
            len(contents) <= 4096
            and MARKER_FORMAT.fullmatch(contents.decode("utf-8")) is not None
        )
    except (FileNotFoundError, UnicodeError):
        return False


def require_same_entry(parent: int, name: str, entry: int) -> None:
    current = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not os.path.samestat(current, os.fstat(entry)):
        raise OSError("entry changed during cleanup")


def validate_payload(name: str, info: os.stat_result, cutoff: float) -> None:
    if RETAINED_NAME.search(name) or Path(name).suffix.lower() in (
        RETAINED_SUFFIXES
    ):
        raise OSError("contains a protected artifact name")
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise OSError("contains an entry writable by another user")
    if info.st_mtime >= cutoff:
        raise OSError("contains an entry newer than the retention cutoff")
    if stat.S_ISDIR(info.st_mode):
        return
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OSError("contains a linked or special entry")


def walk(
    run: int,
    mount: Filesystem,
    cutoff: float,
    *,
    delete: bool,
    run_root: bool = False,
) -> None:
    for name in sorted(os.listdir(run)):
        if run_root and name == MARKER:
            continue
        with opened(name, ENTRY, dir_fd=run) as entry:
            require_mount(entry, mount)
            info = os.fstat(entry)
            validate_payload(name, info, cutoff)
            directory = stat.S_ISDIR(info.st_mode)
            if run_root and (name not in SCRATCH_DIRS or not directory):
                raise OSError("contains an entry outside the scratch layout")
            if directory:
                with opened(".", DIRECTORY, dir_fd=entry) as child:
                    walk(child, mount, cutoff, delete=delete)
                if delete:
                    require_same_entry(run, name, entry)
                    os.rmdir(name, dir_fd=run)
            elif delete:
                require_same_entry(run, name, entry)
                os.unlink(name, dir_fd=run)


def clean_run(
    root: int, name: str, mount: Filesystem, cutoff: float, *, dry_run: bool
) -> str | None:
    if RUN_NAME.fullmatch(name) is None:
        return None
    with opened(name, ENTRY, dir_fd=root) as entry:
        info = os.fstat(entry)
        if not stat.S_ISDIR(info.st_mode):
            return None
        require_mount(entry, mount)
        with opened(".", DIRECTORY, dir_fd=entry) as run:
            if not eligible(run, mount, cutoff):
                return None
            validate_payload(name, info, cutoff)
            # Check the whole tree before removing anything, then recheck
            # mounts during deletion in case the tree changed.
            walk(run, mount, cutoff, delete=False, run_root=True)
            if dry_run:
                return "Would remove"
            if not eligible(run, mount, cutoff):
                return None
            require_same_entry(root, name, entry)
            walk(run, mount, cutoff, delete=True, run_root=True)
            os.unlink(MARKER, dir_fd=run)
        require_same_entry(root, name, entry)
        os.rmdir(name, dir_fd=root)
        return "Removed"


def print_report(message: str, *, error: bool = False) -> None:
    print(message, file=sys.stderr if error else sys.stdout, flush=True)


def clean(path: Path, cutoff: float, *, dry_run: bool, report) -> int:
    root = open_root(path)
    failures = 0
    try:
        flock(root, LOCK_EX | LOCK_NB)
        mount = filesystem(root)
        for name in sorted(os.listdir(root)):
            try:
                action = clean_run(root, name, mount, cutoff, dry_run=dry_run)
            except OSError as error:
                failures += 1
                report(
                    f"Could not finish {str(path / name)!r}: {error}",
                    error=True,
                )
            else:
                if action:
                    report(f"{action} {str(path / name)!r}")
    finally:
        os.close(root)
    return int(bool(failures))


def run_cleanup(args: argparse.Namespace, report) -> int:
    try:
        return clean(
            args.scratch_root,
            time.time() - args.days * DAY,
            dry_run=args.dry_run,
            report=report,
        )
    except (OSError, ValueError) as error:
        report(f"Scratch cleanup failed: {error}", error=True)
        return 1


class CleanupLog(RotatingFileHandler):
    def handleError(self, record):
        # Stop cleanup if it can no longer record removals.
        raise OSError("cannot write scratch cleanup log") from sys.exc_info()[
            1
        ]


def run_logged(args: argparse.Namespace) -> int:
    handler = CleanupLog(
        args.log_file,
        maxBytes=LOG_MAX_BYTES,
        backupCount=1,
        encoding="utf-8",
        errors="backslashreplace",
    )
    formatter = logging.Formatter(
        "%(asctime)sZ %(levelname)s %(message)s", "%Y-%m-%dT%H:%M:%S"
    )
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    logger = logging.Logger(__name__)
    logger.addHandler(handler)

    def report(message: str, *, error: bool = False) -> None:
        logger.log(logging.ERROR if error else logging.INFO, message)

    try:
        report("Scratch cleanup started")
        status = run_cleanup(args, report)
        report(
            f"Scratch cleanup finished (status {status})", error=bool(status)
        )
        return status
    finally:
        handler.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scratch_root", type=Path)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--log-file", type=Path, help="append to a rotating log"
    )
    args = parser.parse_args(argv)
    if args.days < 1:
        parser.error("--days must be a positive integer")
    if os.geteuid() == 0:
        parser.error("refusing to run as root")
    if args.log_file is None:
        return run_cleanup(args, print_report)
    try:
        return run_logged(args)
    except OSError as error:
        print_report(f"Scratch cleanup log failed: {error}", error=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
