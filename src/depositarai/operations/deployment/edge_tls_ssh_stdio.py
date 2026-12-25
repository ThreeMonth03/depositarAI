#!/usr/bin/env python3
"""Serve a private SSH session with a deadline on client input."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path
from select import select
from types import FrameType

INPUT_TIMEOUT = 30


def input_expired(_signum: int, _frame: FrameType | None):
    raise TimeoutError


def relay_input(server: subprocess.Popen[bytes]):
    if server.stdin is None:
        raise BrokenPipeError
    while server.poll() is None:
        if not select([0], [], [], 1)[0]:
            continue
        data = os.read(0, 65536)
        if not data:
            return
        signal.alarm(INPUT_TIMEOUT)
        server.stdin.write(data)
        server.stdin.flush()


def main():
    if os.environ.get("SSH_ORIGINAL_COMMAND") != "edge-tls-transport":
        return 1
    config = Path.home() / ".config/depositar-edge-tls/sshd.conf"
    signal.signal(signal.SIGALRM, input_expired)
    with subprocess.Popen(
        ["/usr/sbin/sshd", "-i", "-f", config], stdin=subprocess.PIPE
    ) as server:
        try:
            # Busy listeners can keep sshd's idle poll from timing out.
            signal.alarm(INPUT_TIMEOUT)
            relay_input(server)
        except (BrokenPipeError, TimeoutError):
            return 1
        finally:
            signal.alarm(0)
            if server.poll() is None:
                server.kill()
    return server.returncode


if __name__ == "__main__":
    sys.exit(main())
