"""Share worker slots across local CI containers through their scratch bind."""

import fcntl
from collections.abc import Iterator
from contextlib import contextmanager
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
