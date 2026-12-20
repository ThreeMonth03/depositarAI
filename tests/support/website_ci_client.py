"""Track commands and child processes in isolated website CI tests."""

#!
import json
import os
import sys
import time
from pathlib import Path

root = Path(os.environ["DEPOSITAR_WEB_CI_TEST_ROOT"])
mode = os.environ["DEPOSITAR_WEB_CI_TEST_MODE"]
suite = os.environ["DEPOSITAR_WEB_CI_TEST_SUITE"]
arguments = sys.argv[1:]


def wait_for_marker(name, process=None):
    """Wait for the other fake client to reach the expected phase."""
    marker = root / name
    deadline = time.monotonic() + float(
        os.environ["DEPOSITAR_WEB_CI_TEST_TIMEOUT"]
    )
    while not marker.exists():
        if process is not None and process.poll() is not None:
            raise RuntimeError(f"fixture exited before writing {name}")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"fixture did not write {name}")
        time.sleep(0.02)


def record(kind):
    with (root / "calls.jsonl").open("a") as stream:
        stream.write(json.dumps([kind, arguments]) + "\n")
