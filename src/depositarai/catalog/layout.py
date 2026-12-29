"""The names, versions and fixed policy written into every bundle."""

from . import resources
from .metadata import (
    ARRAY_LIMITS,
    MAX_RESOURCES,
    STRING_LIMITS,
)
from .policy import (
    CATALOG_LABEL,
    CATALOG_SEARCH_ROLE,
    CATALOG_VIRTUAL_HOST,
    MAX_DOCUMENT_LINE_BYTES,
    MAX_DOCUMENTS,
)

MAX_MANIFEST_BYTES = 64 * 1024

MAX_ARTIFACT_COMPRESSED_BYTES = 64 * 1024 * 1024


MAX_ARTIFACT_EXPANDED_BYTES = 128 * 1024 * 1024


SOURCE_NAME = "source.jsonl.gz"
CORPUS_NAME = "corpus.v2.jsonl.gz"
DOCUMENTS_NAME = "fess-documents.jsonl.gz"
RESOURCE_CONTEXT_NAME = "resource-context.v1.jsonl.gz"
MANIFEST_NAME = "bundle-manifest.json"

ARTIFACT_VERSIONS = {
    SOURCE_NAME: 1,
    CORPUS_NAME: 2,
    DOCUMENTS_NAME: 1,
    RESOURCE_CONTEXT_NAME: 1,
}
ARTIFACT_NAMES = tuple(ARTIFACT_VERSIONS)
BUNDLE_FILES = ARTIFACT_NAMES + (MANIFEST_NAME,)

FESS_FIELD_ALLOWLIST = frozenset(
    {
        "url",
        "title",
        "important_content",
        "content",
        "mimetype",
        "filetype",
        "label",
        "lang",
        "role",
        "boost",
        "virtual_host",
        "dataset_id",
        "name",
        "notes",
        "organization_id",
        "organization_name",
        "organization_title",
        "tags",
        "groups",
        "resource_formats",
        "license_id",
        "license_title",
        "metadata_created",
        "metadata_modified",
        "resource_count",
        "resource_context",
    }
)


INPUT_LIMITS = {
    "compressed_bytes_max": 64 * 1024 * 1024,
    "expanded_bytes_max": 128 * 1024 * 1024,
    "line_bytes_max": 1024 * 1024,
    "rows_max": MAX_DOCUMENTS,
    "json_nesting_max": 32,
}

POLICY = {
    "input": {
        **INPUT_LIMITS,
        "rows_min": 1,
        "resources_per_dataset_max": MAX_RESOURCES,
        "regular_file": True,
        "no_symlink": True,
        "link_count": 1,
        "owner": "effective_uid",
        "strict_utf8": True,
        "strict_json": True,
    },
    "selection": {"private": False, "state": "active", "type": "dataset"},
    "output": {
        "artifact_compressed_bytes_max": MAX_ARTIFACT_COMPRESSED_BYTES,
        "artifact_expanded_bytes_max": MAX_ARTIFACT_EXPANDED_BYTES,
        "artifact_line_bytes_max": MAX_DOCUMENT_LINE_BYTES,
        "artifact_records_min": 1,
        "artifact_records_max": MAX_DOCUMENTS,
        "gzip_mtime": 0,
        "file_mode": "0400",
        "directory_mode": "0500",
    },
    "normalization": {
        "unicode": "NFKC",
        "html": "text-only; script/style/noscript removed",
        "controls": "Unicode Cc/Cf removed",
        "string_character_limits": STRING_LIMITS,
        "array_item_limits": ARRAY_LIMITS,
    },
    "fess": {
        "field_allowlist": sorted(FESS_FIELD_ALLOWLIST),
        "fixed_label": CATALOG_LABEL,
        # The Documents API accepts already-encoded role values. ``{role}``
        # is UI/config notation and is not expanded by bulk registration.
        "role": [CATALOG_SEARCH_ROLE],
        "boost": 1.0,
        "virtual_host": [CATALOG_VIRTUAL_HOST],
        "resource_download_url_field_included": False,
        "resource_landing_url_field_included": True,
        "email_addresses": False,
        "raw_spatial": False,
    },
    "resource_context": {
        "resources_per_dataset_max": resources.MAX_RESOURCES,
        "columns_per_resource_max": resources.MAX_COLUMNS,
        "column_characters_max": resources.MAX_COLUMN_CHARS,
        "column_total_characters_max": resources.MAX_COLUMN_TOTAL_CHARS,
        "excerpt_characters_max": resources.MAX_EXCERPT_CHARS,
        "index_text_characters_max": resources.MAX_INDEX_TEXT_CHARS,
    },
    "dataset_id_digest_encoding": (
        "lowercase UUIDs sorted, one UTF-8 ID plus LF per record"
    ),
}
