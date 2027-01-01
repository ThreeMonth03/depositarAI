"""Check that a worker can wake the asyncio loop before waiting for it."""

import asyncio
import socket
import threading
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any


def expire_after(started: Callable[[], Awaitable[object]]):
    """Let the worker reach the test barrier before the caller times out."""

    async def wait_for(future: asyncio.Future[Any], *, timeout: float):
        assert timeout > 0
        await started()
        return await asyncio.wait_for(future, timeout=0)

    return SimpleNamespace(
        get_running_loop=asyncio.get_running_loop,
        wait_for=wait_for,
        TimeoutError=asyncio.TimeoutError,
    )


def require_thread_wakeup():
    worker = threading.Thread()
    try:
        worker.start()
    except (RuntimeError, OSError) as error:
        raise RuntimeError("This shell cannot start threads.") from error
    worker.join()

    # asyncio silently drops a failed wakeup write. Some shells allow
    # socketpair() but deny send(), leaving the loop asleep in select().
    try:
        reader, writer = socket.socketpair()
        with reader, writer:
            writer.send(b"\0")
    except OSError as error:
        raise RuntimeError(
            "This shell cannot use the socket pair that wakes asyncio."
        ) from error
