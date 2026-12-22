"""Track commands and child processes in isolated website CI tests."""

import json
import os
import signal
import sys
import time
from pathlib import Path

root = Path(os.environ["DEPOSITAR_WEB_CI_TEST_ROOT"])
mode = os.environ["DEPOSITAR_WEB_CI_TEST_MODE"]
job = os.environ["DEPOSITAR_WEB_CI_TEST_JOB"]
arguments = sys.argv[1:]
SIGNALS = {"signal-term": signal.SIGTERM, "signal-int": signal.SIGINT}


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


def start_work():
    """Overlap the job's first work with its background image pull."""
    (root / "work-started").touch()
    if mode not in {"cached", "redis-client"}:
        wait_for_marker("pull-pid")


def fail_here():
    """Fail or interrupt the job as the test mode asks."""
    if mode == "early-failure":
        sys.exit(19)
    if mode in SIGNALS:
        os.kill(os.getppid(), SIGNALS[mode])
        sys.exit(0)


def record(kind):
    with (root / "calls.jsonl").open("a") as stream:
        stream.write(json.dumps([kind, arguments]) + "\n")
