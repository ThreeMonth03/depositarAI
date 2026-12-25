"""Display bounds shared by catalog readers and serving schemas."""

from depositarai.catalog.policy import MAX_CATALOG_LABEL
from depositarai.catalog.query import MAX_TOP_K
from depositarai.catalog.resources import (
    MAX_COLUMN_TOTAL_CHARS,
    MAX_COLUMNS,
    MAX_EXCERPT_CHARS,
    MAX_RESOURCE_NAME_CHARS,
    MAX_RESOURCES,
    MAX_URL_CHARS,
)

# Keep these values aligned with the catalog normalization limits.
DISPLAY_STRING_LIMITS = {
    "notes": 32_768,
    "remarks": 32_768,
    "process_step": 32_768,
    "resource_name": 512,
    "resource_description": 16_384,
    "resource_url": 2_048,
    "list_item": 512,
}

MAX_RETRIEVED = 2 * MAX_TOP_K
MAX_CARD_LANGUAGES = 32
MAX_CARD_PRESENTATION_BYTES = 10 * 1024
RESULT_TEXT_LIMITS = {
    "dataset_id": 36,
    "name": 256,
    "title": 512,
    "url": 4_096,
    "notes": 32_768,
    "organization_id": 512,
    "organization_name": 512,
    "organization_title": 512,
    "license_id": 512,
    "license_title": 512,
    "metadata_created": 128,
    "metadata_modified": 128,
}
RESULT_ARRAY_LIMITS = {"tags": 128, "groups": 64, "resource_formats": 256}
MAX_RESULT_ITEM_CHARS = 1_024

# Text excludes controls. Four bytes cover any UTF-8 character or JSON
# escape. Count quotes and separators separately for every array entry.
_RESOURCE_CHARS = (
    MAX_RESOURCE_NAME_CHARS
    + MAX_URL_CHARS
    + MAX_COLUMN_TOTAL_CHARS
    + MAX_EXCERPT_CHARS
)
_RESULT_CHARS = (
    sum(RESULT_TEXT_LIMITS.values())
    + sum(RESULT_ARRAY_LIMITS.values()) * MAX_RESULT_ITEM_CHARS
    + (MAX_CARD_LANGUAGES + 1) * MAX_CATALOG_LABEL  # languages and licence
    + 2 * 128  # coverage endpoints
    + MAX_RESOURCES * _RESOURCE_CHARS
)
_ARRAY_ITEMS = (
    sum(RESULT_ARRAY_LIMITS.values())
    + MAX_CARD_LANGUAGES
    + MAX_RESOURCES * MAX_COLUMNS
)
# Allow 4 KiB per row for keys, fixed labels, IDs, scores and punctuation.
# The envelope includes the echoed conditions (up to 32 catalog labels).
MAX_RETRIEVAL_REPLY_BYTES = 128 * 1024 + MAX_RETRIEVED * (
    4 * (_RESULT_CHARS + _ARRAY_ITEMS) + MAX_CARD_PRESENTATION_BYTES + 4096
)
