"""Check space for k3s images before importing them or releasing."""

import argparse
import os
import sys
from pathlib import Path


def _usage(path: Path) -> tuple[float, os.statvfs_result]:
    """Include reserved blocks in pressure, as kubelet does."""
    if not path.is_dir():
        raise ValueError("image filesystem path must be a directory")
    fs = os.statvfs(path)
    if fs.f_blocks <= 0 or not 0 <= fs.f_bavail <= fs.f_blocks:
        raise ValueError("invalid image filesystem capacity")
    return 100 * (fs.f_blocks - fs.f_bavail) / fs.f_blocks, fs


def check(path: Path, *, reserve: bool = False) -> int:
    try:
        percent, fs = _usage(path)
        # One release (release.md), with usage strictly below 80%.
        blocks = fs.f_bavail - fs.f_blocks // 5
        missing = (12_000_000_000 if reserve else 0) + 1
        missing -= blocks * fs.f_frsize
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
    parser.add_argument("action", choices=("check", "guard", "reserve"))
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
    return check(args.path, reserve=args.action == "reserve")


if __name__ == "__main__":
    raise SystemExit(main())
