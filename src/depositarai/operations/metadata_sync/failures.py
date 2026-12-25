"""Say in words why a sync failed, for each code."""

from depositarai.catalog.build import policy

FAILURE_DESCRIPTIONS = {
    "source_catalog_too_large": (
        f"Set site.filter to select at most {policy.MAX_ROWS} datasets."
    ),
    "timeout": "Metadata download timed out or the sync budget expired.",
    "source_incomplete": "The source page was incomplete or oversized.",
    "source_page_missing": "An empty source page reported remaining datasets.",
    "source_count_changed": "The dataset count changed during download.",
    "source_content_changed": "Metadata differed between complete scans.",
    "source_http_5xx": "The metadata source returned a server error.",
    "source_connection_failed": "The metadata source connection failed.",
    "source_http_status": "The source returned an unexpected HTTP status.",
    "source_http_headers": "Source response headers failed validation.",
    "source_page_limit": "The source page failed its byte limit check.",
    "source_tls_certificate": "Source TLS certificate verification failed.",
    "source_json_invalid": "The source response failed strict JSON decoding.",
    "source_action_failed": "The source action did not report success.",
    "source_page_invalid": "The source result was not a page object.",
    "source_record_invalid": (
        "Check for a missing ID, a non-public record or too many refusals. "
        "See the refusal counts and check site.types and site.fields."
    ),
    "source_id_order": "Source dataset IDs repeated or were out of order.",
    "source_snapshot_limit": "The source snapshot exceeded a dataset limit.",
    "source_invalid": "The source response failed validation.",
    "clock_invalid": "The operator clock returned an invalid timestamp.",
    "clock_reversed": "The operator clock moved backward during observation.",
    "clock_future": "Retained source evidence has a future timestamp.",
    "evidence_invalid": "Source observation evidence failed validation.",
    "io_failure": "Metadata sync could not complete an I/O operation.",
    "sync_invalid": "Metadata sync inputs or local records failed validation.",
    "unexpected_failure": "Metadata sync failed unexpectedly.",
}
