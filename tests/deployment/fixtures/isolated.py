"""Run import probes without installed packages or caller settings."""

import subprocess
import sys

from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()


def run_isolated(*args: str):
    # -I ignores PYTHONPATH and the settings of the caller, -S needs no
    # installed package, and -B writes no file into the checkout.
    return subprocess.run(
        [sys.executable, "-I", "-S", "-B", *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
