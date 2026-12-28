"""Check that a worker can wake the asyncio loop before waiting for it."""

import socket
import threading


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
