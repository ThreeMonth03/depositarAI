"""Limits for admitting a source snapshot and publishing its bundle."""

from depositarai.catalog.layout import INPUT_LIMITS
from depositarai.catalog.metadata import MetadataError

BundleError = MetadataError
LOCK_NAME = ".catalog-bundle.lock"

MAX_COMPRESSED_BYTES = INPUT_LIMITS["compressed_bytes_max"]
MAX_EXPANDED_BYTES = INPUT_LIMITS["expanded_bytes_max"]
MAX_LINE_BYTES = INPUT_LIMITS["line_bytes_max"]
MAX_ROWS = INPUT_LIMITS["rows_max"]
MAX_NESTING = INPUT_LIMITS["json_nesting_max"]
