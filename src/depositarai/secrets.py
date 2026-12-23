"""Read private hexadecimal keys without trusting mutable file metadata."""

import os
import re
from pathlib import Path

from depositarai.private_files import is_private_file, unchanged


def read_secret(path: Path) -> str:
    fd = os.open(
        path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    )
    try:
        metadata = os.fstat(fd)
        if not is_private_file(
            metadata, (0o400, 0o600)
        ) or metadata.st_size not in (64, 65):
            raise ValueError("invalid secret file")
        raw = os.read(fd, 66)
        if not unchanged(metadata, fd, path):
            raise ValueError("secret changed during read")
    finally:
        os.close(fd)
    value = raw.decode("ascii").removesuffix("\n")
    if re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise ValueError("invalid secret format")
    return value
