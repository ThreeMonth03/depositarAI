"""Errors that a catalog build may report."""


class CatalogBuildError(ValueError):
    """A check of the new catalog failed."""


DIRECT_WRITE_CODES = frozenset(
    {
        "catalog_direct_index_create_ack_invalid",
        "catalog_direct_index_response_invalid",
        "catalog_direct_index_schema_mismatch",
        "catalog_direct_intent_record_invalid",
        "catalog_direct_intent_digest_mismatch",
        "catalog_direct_readback_intent_mismatch",
        "catalog_direct_document_mismatch",
        "catalog_direct_mget_request_failed",
        "catalog_direct_mget_count_mismatch",
        "catalog_direct_mget_item_invalid",
        "catalog_direct_mget_source_invalid",
        "catalog_direct_bulk_request_failed",
        "catalog_direct_bulk_response_invalid",
        "catalog_direct_bulk_item_invalid",
        "catalog_direct_bulk_shards_invalid",
        "catalog_direct_bulk_entry_too_large",
        "catalog_direct_embedding_request_invalid",
        "catalog_direct_embedding_count_mismatch",
        "catalog_direct_retry_payload_missing",
        "catalog_direct_refresh_request_failed",
        "catalog_direct_refresh_shards_invalid",
    }
)
