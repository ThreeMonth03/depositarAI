"""Canonical JSON fingerprints for operator records."""

import hashlib
from typing import Any

from depositarai.serialization import canonical_json


def canonical_json_sha256(value: Any) -> str:
    """Hash the compact, newline-terminated UTF-8 JSON representation."""
    return hashlib.sha256(canonical_json(value)).hexdigest()
