"""Closed release acceptance details shared by probes, CLI and receipts."""

KEYS = ("acceptance_failure", "acceptance_cleanup_failure")
STAGES = frozenset(
    {
        "warmup",
        "api_readiness",
        "website_probe",
        "first_turn",
        "overview",
        "second_turn",
        "reset",
        "cleanup",
    }
)
CODES = frozenset(
    {
        "warmup_failed",
        "warmup_contract",
        "warmup_identity",
        "probe_model_identity",
        "probe_inventory_invalid",
        "probe_resident_identity",
        "probe_resident_metrics",
        "probe_completion_invalid",
        "probe_visible_invalid",
        "probe_completion_metrics",
        "probe_context_invalid",
        "probe_context_not_resident",
        "probe_gpu_not_full",
        "probe_response_invalid",
        "probe_redirect_refused",
        "probe_deadline_exceeded",
        "api_probe_failed",
        "settings",
        "bundle",
        "version",
        "readiness",
        "web_probe_failed",
        "website_revision",
        "website_origin",
        "website_health",
        "website_assets",
        "session",
        "turn",
        "search_contract",
        "card_identity",
        "overview",
        "overview_sources",
        "overview_refusal",
        "refinement",
        "reset",
        "reset_old_token",
        "session_reuse",
        "cleanup",
        "http_contract",
        "deadline",
        "http_timeout",
        "transport_failed",
        "probe_failed",
        "release_probe_command_failed",
        "release_probe_deadline_exceeded",
        "release_probe_output_invalid",
        "release_probe_warmup_contract_invalid",
        "release_probe_api_contract_invalid",
        "release_probe_web_contract_invalid",
    }
)
FALLBACKS = ("rerank_timeout", "rerank_busy", "rerank_unavailable", "other")
TIMEOUTS = {
    "deadline": "probe_deadline",
    "probe_deadline_exceeded": "probe_deadline",
    "release_probe_deadline_exceeded": "probe_deadline",
    "http_timeout": "http",
    "release_probe_command_failed": "command",
}
_REQUIRED = frozenset({"stage", "code", "elapsed_ms"})
_OPTIONAL = frozenset({"http_status", "rerank_fallback", "timeout_kind"})


def valid_detail(value):
    """Accept only fixed classifications and bounded JSON integers."""
    if (
        type(value) is not dict
        or not _REQUIRED <= value.keys() <= _REQUIRED | _OPTIONAL
    ):
        return False
    stage, code, elapsed = (
        value[key] for key in ("stage", "code", "elapsed_ms")
    )
    status = value.get("http_status")
    return (
        type(stage) is str
        and stage in STAGES
        and type(code) is str
        and code in CODES
        and type(elapsed) is int
        and 0 <= elapsed <= 2**31 - 1
        and (
            "http_status" not in value
            or type(status) is int
            and 100 <= status <= 599
        )
        and (
            "rerank_fallback" not in value
            or type(value["rerank_fallback"]) is str
            and value["rerank_fallback"] in FALLBACKS
        )
        and (
            "timeout_kind" not in value
            or type(value["timeout_kind"]) is str
            and value["timeout_kind"] == TIMEOUTS.get(code)
        )
    )


def valid_fields(value):
    """Validate an optional primary failure and separate cleanup failure."""
    primary, cleanup = KEYS
    if primary in value and not valid_detail(value[primary]):
        return False
    return cleanup not in value or (
        primary in value
        and value[primary]["stage"] != "cleanup"
        and valid_detail(value[cleanup])
        and value[cleanup]["stage"] == "cleanup"
    )


def fields(value):
    """Select a validated failure from a probe, exception or receipt."""
    selected = {key: value[key] for key in KEYS if key in value}
    return selected if valid_fields(selected) else {}
