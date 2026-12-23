"""Share worker slots across local CI containers through their scratch bind."""

import fcntl
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from time import sleep


@contextmanager
def worker_slot(directory: Path) -> Iterator[None]:
    """Hold one of the directory's slot files until the work exits."""
    while True:
        for slot in directory.iterdir():
            with slot.open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                yield
                return
        sleep(0.02)


@contextmanager
def worker_slots(directory: Path, count: int) -> Iterator[None]:
    """Hold several slots, or all of them if there are fewer.

    Only one check may need more than one. Two could wait for each other.
    """
    with ExitStack() as held:
        for _ in range(min(count, len(list(directory.iterdir())))):
            held.enter_context(worker_slot(directory))
        yield
