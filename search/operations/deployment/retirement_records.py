"""Read a retirement receipt across its link/unlink publication boundary."""

import os
import re
import stat

from search.operations.shared import private_io
from search.operations.state import MAX_BYTES
from search.serialization import strict_json


_TEMP = re.compile(r"\.record-[0-9a-f]{32}")


def _linked_data(parent, name, expected):
    fd = os.open(
        name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
    )
    with os.fdopen(fd, "rb") as stream:
        if private_io.identity(os.fstat(fd)) != expected:
            raise ValueError("retirement_receipt_changed")
        data = stream.read(MAX_BYTES + 1)
        if (
            not 1 <= len(data) <= MAX_BYTES
            or private_io.identity(os.fstat(fd)) != expected
        ):
            raise ValueError("retirement_receipt_changed")
        return data


def _linked_receipt(parent, name, verify):
    def identity(entry):
        return private_io.identity(
            os.stat(entry, dir_fd=parent, follow_symlinks=False)
        )

    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    expected = private_io.identity(info)
    if (
        info.st_nlink != 2
        or info.st_uid != os.geteuid()
        or not stat.S_ISREG(info.st_mode)
        or stat.S_IMODE(info.st_mode) != 0o600
    ):
        raise ValueError("retirement_receipt_unsafe")
    aliases = [
        entry
        for entry in os.listdir(parent)
        if _TEMP.fullmatch(entry) and identity(entry) == expected
    ]
    if len(aliases) != 1:
        raise ValueError("retirement_receipt_unsafe")
    alias = aliases[0]
    data = _linked_data(parent, name, expected)
    if data != _linked_data(parent, alias, expected):
        raise ValueError("retirement_receipt_changed")
    value = strict_json(data)
    if verify is not None:
        verify()
        if identity(name) != expected or identity(alias) != expected:
            raise ValueError("retirement_receipt_changed")
        os.unlink(alias, dir_fd=parent)
        os.fsync(parent)
    return value


def read(parent, name, *, verify=None):
    """Repair a recognized publication alias under the caller’s locks."""
    try:
        return strict_json(
            private_io.read_file(parent, name, mode=0o600, max_bytes=MAX_BYTES)
        )
    except ValueError:
        return _linked_receipt(parent, name, verify)
