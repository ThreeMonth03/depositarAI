"""The limits that a page or a document tells visitors.

``limits.json`` has each number once, and the name says its unit. The page gets
the file through ``web/generate-contract.js``. Files that can't read it, such
as the Helm chart, repeat the number. A test compares them with the file.
"""

from pathlib import Path

from depositarai.serialization import strict_json

LIMITS: dict[str, int] = strict_json(
    Path(__file__).with_name("limits.json").read_bytes()
)

DEFAULT_TRACE_TTL = LIMITS["sharedRecordDays"] * 86400
