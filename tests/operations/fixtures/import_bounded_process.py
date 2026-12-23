"""Import bounded capture with runtime I/O blocked."""

import builtins
import os
import selectors
import socket
import subprocess
import sys


def main():
    sys.path.insert(0, sys.argv[1] + "/src")

    def unexpected(*args, **kwargs):
        raise AssertionError("runtime IO during helper import")

    builtins.open = os.open = os.read = os.write = os.killpg = unexpected
    subprocess.Popen = socket.create_connection = unexpected
    selectors.DefaultSelector = unexpected
    from depositarai.operations.shared import bounded_process

    assert callable(bounded_process.captured_pipes)
    for name in (
        "depositarai.api",
        "depositarai.operations.deployment",
        "depositarai.operations.catalog",
        "depositarai.operations.metadata_sync",
        "depositarai.operations.shared.runtime_probe",
        "fastapi",
        "django",
        "rest_framework",
        "adrf",
        "pydantic",
        "torch",
    ):
        assert not any(
            key == name or key.startswith(name + ".") for key in sys.modules
        ), name


if __name__ == "__main__":
    main()
