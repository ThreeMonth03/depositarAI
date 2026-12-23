"""Read and lock the k3s refresh journal shared by refresh and release."""

from depositarai.operations.shared import private_io
from depositarai.serialization import strict_json

NAMESPACE = "depositarai-shadow"
API = "conversation-api"
SLOT = "depositarai-catalog-slot"
STATE = "refresh.json"
MAX_BYTES = 32768


def read_record(fd):
    """Read an existing private journal under the opened refresh root."""
    return strict_json(
        private_io.read_file(fd, STATE, mode=0o600, max_bytes=MAX_BYTES)
    )
