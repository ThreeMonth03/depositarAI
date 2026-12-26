"""Measure the filesystem available to the k3s image store."""

import argparse
import json
import os
import sys
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

METRIC = "depositar_image_filesystem_used_percent"
INODES = "depositar_image_filesystem_inodes_used_percent"


def _usage(path: Path):
    """Include reserved blocks in pressure, as kubelet does."""
    if not path.is_dir():
        raise ValueError("image filesystem path must be a directory")
    fs = os.statvfs(path)
    if fs.f_blocks <= 0 or not 0 <= fs.f_bavail <= fs.f_blocks:
        raise ValueError("invalid image filesystem capacity")
    return 100 * (fs.f_blocks - fs.f_bavail) / fs.f_blocks, fs


def metrics(mount: Path, node: str) -> bytes:
    percent, fs = _usage(mount)
    usage = {METRIC: percent}
    if fs.f_files > 0 and 0 <= fs.f_favail <= fs.f_files:
        usage[INODES] = 100 * (fs.f_files - fs.f_favail) / fs.f_files
    return "".join(
        f"# TYPE {name} gauge\n{name}{{node={json.dumps(node)}}} {value}\n"
        for name, value in usage.items()
    ).encode()


class MetricsHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, mount: Path, node: str, **kwargs):
        self.mount = mount
        self.node = node
        super().__init__(*args, **kwargs)

    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        try:
            body = metrics(self.mount, self.node)
        except (OSError, ValueError):
            self.send_error(503, "Image filesystem usage unavailable")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_request(self, code="-", size="-"):
        # Prometheus scrapes every 15 seconds.
        if code != 200:
            super().log_request(code, size)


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
    parser.add_argument(
        "action", choices=("check", "guard", "reserve", "serve")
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
    if args.action == "serve":
        handler = partial(
            MetricsHandler, mount=args.path, node=os.environ["NODE_NAME"]
        )
        with HTTPServer(("127.0.0.1", 9808), handler) as server:
            server.serve_forever()
        return 0
    return check(args.path, reserve=args.action == "reserve")


if __name__ == "__main__":
    raise SystemExit(main())
