"""Read and lock the k3s refresh journal shared by refresh and release."""

import fcntl
import os
from contextlib import contextmanager

from search.operations.shared import private_io
from search.serialization import strict_json

NAMESPACE = "depositarai-shadow"
API = "conversation-api"
SLOT = "depositarai-catalog-slot"
STATE = "refresh.json"
MAX_BYTES = 32768


@contextmanager
def exclusive(root):
    """Hold the refresh root's exclusive lock while using its journal."""
    fd = private_io.open_directory(root)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        private_io.verify_directory(fd, root)
        yield fd
    finally:
        os.close(fd)


def read_record(fd):
    """Read an existing private journal under the opened refresh root."""
    return strict_json(
        private_io.read_file(fd, STATE, mode=0o600, max_bytes=MAX_BYTES)
    )
