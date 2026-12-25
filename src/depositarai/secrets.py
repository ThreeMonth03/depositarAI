"""Read private keys without trusting mutable file metadata."""

import os
import re
from collections.abc import Sequence
from pathlib import Path

from depositarai.private_files import is_private_file, unchanged

HEX_KEY = r"[0-9a-f]{64}"
# The key of a service that we ask, without the line break after it
SERVICE_KEY = r"[!-~]{1,4095}"


def read_secret(
    path: Path, form: str = HEX_KEY, sizes: Sequence[int] = (64, 65)
) -> str:
    """Read a key of one line. A key of our own has 64 hexadecimal digits."""
    fd = os.open(
        path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    )
    try:
        metadata = os.fstat(fd)
        if (
            not is_private_file(metadata, (0o400, 0o600))
            or metadata.st_size not in sizes
        ):
            raise ValueError("invalid secret file")
        raw = os.read(fd, max(sizes) + 1)
        if not unchanged(metadata, fd, path):
            raise ValueError("secret changed during read")
    finally:
        os.close(fd)
    return one_line(raw, form)


def one_line(raw: bytes, form: str) -> str:
    """Return a key without the line break that can follow it."""
    value = raw.decode("ascii").removesuffix("\n")
    if re.fullmatch(form, value) is None:
        raise ValueError("invalid secret format")
    return value
