"""Check space for k3s images before importing them or releasing."""

import argparse
import os
import stat
import sys
from pathlib import Path


def _usage(path: Path) -> tuple[float, os.statvfs_result]:
    """Include reserved blocks in pressure, as kubelet does."""
    # findmnt prints nothing if it finds no disk.
    if not path.is_absolute() or not stat.S_ISDIR(path.stat().st_mode):
        raise ValueError("give the absolute path of a folder")
    fs = os.statvfs(path)
    if fs.f_blocks <= 0 or not 0 <= fs.f_bavail <= fs.f_blocks:
        raise ValueError("invalid image filesystem capacity")
    return 100 * (fs.f_blocks - fs.f_bavail) / fs.f_blocks, fs


RESERVE = 12_000_000_000


def _room(fs: os.statvfs_result):
    # One release, with usage strictly below 80%.
    return (fs.f_bavail - fs.f_blocks // 5) * fs.f_frsize


def preview(path: Path, beside: int):
    """Say whether the images fit.

    :param beside: what else the installation writes to this disk before them
    """
    print(
        f"The images need {RESERVE // 10**9} GB for {path}. "
        "That disk must stay below 80% used."
    )
    try:
        percent, fs = _usage(path)
    except PermissionError:
        print(
            "This account may not enter the folder. How to allow it: "
            "docs/guide/operations/recovery.md#the-disk-with-the-images"
        )
        return
    except (OSError, ValueError):
        print(
            "This folder can't be measured here. "
            "Install Kubernetes on this machine and check again."
        )
        return
    missing = RESERVE + beside + 1 - _room(fs)
    print(f"It is {percent:.2f}% used.")
    if missing > 0:
        print(f"Make room before the installation. Bytes to free: {missing}")
    else:
        print("This leaves enough room.")


def check(path: Path, *, reserve: bool = False) -> int:
    try:
        percent, fs = _usage(path)
        missing = (RESERVE if reserve else 0) + 1 - _room(fs)
    except (OSError, ValueError) as error:
        print(f"Cannot measure image filesystem: {error}", file=sys.stderr)
        return 1
    print(
        f"Image filesystem usage: {percent}% (require below 80%)", flush=True
    )
    if missing <= 0:
        return 0
    print(
        f"Need {missing} bytes more. Make room "
        "(docs/guide/operations/recovery.md#the-disk-with-the-images).",
        file=sys.stderr,
    )
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("check", "guard", "reserve", "preview")
    )
    parser.add_argument(
        "--beside", type=int, default=0, help="only for the preview"
    )
    parser.add_argument("path", type=Path)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.action == "guard":
        if not args.command:
            parser.error("guard requires a release command")
        if check(args.path):
            return 1
        try:
            os.execvp(args.command[0], args.command)
        except OSError as error:
            print(f"Cannot start guarded command: {error}", file=sys.stderr)
            return 1
    if args.command:
        parser.error("only guard takes a release command")
    if args.action == "preview":
        preview(args.path, args.beside)
        return 0
    return check(args.path, reserve=args.action == "reserve")


if __name__ == "__main__":
    raise SystemExit(main())
