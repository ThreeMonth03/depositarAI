"""Read model storage that may hang, without waiting for a stuck read."""

import contextlib
import json
import os
import select
import signal
import threading
from collections.abc import Callable
from typing import Any

from depositarai.serialization import canonical_json

_WORKER_BYTES = 4096


class ModelIntegrityError(ValueError):
    """Model storage could not be read in time."""


def _close_other_descriptors(keep: int):
    for name in os.listdir("/proc/self/fd"):
        fd = int(name)
        if fd > 2 and fd != keep:
            os.closerange(fd, fd + 1)


def _worker(action: Callable[[], Any], write_fd: int):
    _close_other_descriptors(write_fd)
    try:
        result = (True, action())
    except (OSError, ValueError):
        result = (False, None)
    data = canonical_json(result)
    if len(data) <= _WORKER_BYTES:
        os.write(write_fd, data)


def _retire_worker(pid: int):
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGKILL)
    if not os.waitpid(pid, os.WNOHANG)[0]:
        # Hard-mounted NFS can hold a killed task in the kernel. Never join
        # that task on the caller's return path.
        threading.Thread(target=os.waitpid, args=(pid, 0), daemon=True).start()


def _read_worker(read_fd: int, timeout: float):
    poll = select.poll()
    poll.register(read_fd, select.POLLIN)
    if not poll.poll(max(0, int(timeout * 1000))):
        raise ModelIntegrityError("product_model_source_timeout")
    data = os.read(read_fd, _WORKER_BYTES)
    if data:
        readable, result = json.loads(data)
        if readable:
            return result
    raise ModelIntegrityError("product_model_tree_unreadable")


def bounded_model_io(action: Callable[[], Any], *, timeout: float):
    """Run blocking source IO without joining a stuck worker on timeout."""
    read_fd, write_fd = os.pipe()
    try:
        pid = os.fork()
        if pid == 0:
            try:
                os.close(read_fd)
                _worker(action, write_fd)
            finally:
                os._exit(0)
        os.close(write_fd)
        write_fd = None
        try:
            return _read_worker(read_fd, timeout)
        finally:
            _retire_worker(pid)
    finally:
        os.close(read_fd)
        if write_fd is not None:
            os.close(write_fd)
