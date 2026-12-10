"""Read a retirement receipt across its link/unlink publication boundary."""

from search.operations.shared import private_io
from search.operations.state import MAX_BYTES


def read(parent, name, *, verify=None):
    """Repair a recognized publication alias under the caller’s locks."""
    return private_io.read_recoverable_json(
        parent,
        name,
        max_bytes=MAX_BYTES,
        verify=None if verify is None else lambda _value: verify(),
    )
