"""Run the programs of a trial, and say in words what went wrong."""

import json
import os
import subprocess
import time
from pathlib import Path

from depositarai.operations.deployment.refresh.record import NAMESPACE

SCOPE = ("--namespace", NAMESPACE)
OUTPUT_LIMIT = 2048
PAUSE_SECONDS = 10


class TrialError(ValueError):
    """What stopped a trial, for the person who started it."""


def say(text):
    print(text, flush=True)


def run(*command, data="", env=None, timeout: int | None = 60):
    """Return what a program prints, or raise its last words.

    `env` adds variables. Secrets go in through `data`, so that no list of
    processes shows them.
    """
    try:
        return subprocess.run(
            command,
            input=data,
            capture_output=True,
            check=True,
            text=True,
            timeout=timeout,
            env={**os.environ, **(env or {})},
        ).stdout
    except subprocess.CalledProcessError as error:
        # nvidia-smi explains its errors on the standard output.
        words = error.stderr.strip() or error.stdout.strip()
        reason = words[-OUTPUT_LIMIT:]
    except subprocess.TimeoutExpired:
        reason = f"no answer after {timeout} seconds"
    raise TrialError(f"{Path(command[0]).name} failed: {reason}")


def kubectl(*arguments, **options):
    return run("kubectl", *SCOPE, *arguments, **options)


def read(kind, name):
    """Return one object of the cluster, which must be there."""
    return json.loads(kubectl("get", kind, name, "--output=json"))


def look_up(kind, name):
    """Return one object of the cluster, or None if it's missing."""
    text = kubectl("get", kind, name, "--ignore-not-found", "--output=json")
    return json.loads(text) if text else None


def list_all(kinds):
    # With --ignore-not-found, kubectl prints nothing at all for no objects.
    return json.loads(kubectl("get", kinds, "--output=json"))["items"]


def apply(documents):
    """Create or update objects, given as texts in JSON or YAML."""
    kubectl(
        "apply",
        "--server-side",
        "--filename=-",
        data="\n---\n".join(documents),
    )


def wait_for(find_missing, seconds):
    """Wait until nothing is missing any more, or raise what still is."""
    deadline = time.monotonic() + seconds
    while missing := find_missing():
        if time.monotonic() >= deadline:
            raise TrialError(f"{missing} (after {seconds // 60} minutes)")
        time.sleep(PAUSE_SECONDS)
