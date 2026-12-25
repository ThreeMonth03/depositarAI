"""Bound captured pipes for an operator-owned process in a fresh session.

Callers own process creation, environment, umask, final wait and result policy.
This context owns the selector and pipes, and always terminates the spawned
process group, including descendants left behind by an exited leader.
"""

from __future__ import annotations

import os
import selectors
import signal
import subprocess
import time
from collections.abc import Callable, Iterable
from contextlib import contextmanager, suppress


def _pump(
    selector: selectors.BaseSelector,
    chunks: dict[str, list[bytes]],
    *,
    deadline: float,
    max_bytes: int,
    timeout_error: Callable[[], Exception],
    output_error: Callable[[], Exception],
):
    """Drain both outputs under one absolute deadline."""
    size = 0
    while selector.get_map():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise timeout_error()
        for key, _ in selector.select(min(remaining, 0.1)):
            try:
                part = os.read(key.fd, 65536)
            except BlockingIOError:
                continue
            if not part:
                selector.unregister(key.fileobj)
                continue
            size += len(part)
            if size > max_bytes:
                raise output_error()
            chunks[key.data].append(part)


def _cleanup(process: subprocess.Popen[bytes], chunks: Iterable[str]):
    """Terminate the original group before closing its retained pipes."""
    # A child may retain the pipes after the leader exits. Address the
    # original process group even when the leader has already completed.
    try:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        if process.poll() is None:
            process.wait(timeout=5)
    finally:
        for name in chunks:
            stream = getattr(process, name, None)
            if stream is not None:
                with suppress(OSError):
                    stream.close()


@contextmanager
def captured_pipes(
    process: subprocess.Popen[bytes],
    *,
    timeout: float,
    max_bytes: int,
    timeout_error: Callable[[], Exception],
    output_error: Callable[[], Exception],
):
    """Yield remaining wait time and raw stdout/stderr chunk lists.

    The process must have PIPE stdout/stderr and its own session. Error
    factories retain caller diagnostics; final wait errors remain caller
    policy. No bytes are decoded and the cap counts both output streams
    together.
    """
    selector = None
    chunks = {"stdout": [], "stderr": []}
    try:
        selector = selectors.DefaultSelector()
        deadline = time.monotonic() + timeout
        for name in chunks:
            stream = getattr(process, name)
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, name)
        _pump(
            selector,
            chunks,
            deadline=deadline,
            max_bytes=max_bytes,
            timeout_error=timeout_error,
            output_error=output_error,
        )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise timeout_error()
        yield remaining, chunks["stdout"], chunks["stderr"]
    finally:
        try:
            if selector is not None:
                selector.close()
        finally:
            _cleanup(process, chunks)
