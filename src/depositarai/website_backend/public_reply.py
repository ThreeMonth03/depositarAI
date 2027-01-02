"""Project browser response fields at the website boundary."""

import hmac
from collections.abc import Mapping, MutableMapping
from pathlib import Path
from typing import Any, get_args

from django.http.response import ResponseHeaders

from depositarai.api.shared.admission import CHARGED_HEADER
from depositarai.catalog.policy import SHA256_RE
from depositarai.secrets import read_secret

from .identity import QUOTA_REFUND
from .public_models import (
    PublicAccess,
    PublicCommittedTurn,
    PublicExtensionReply,
    PublicHealth,
    PublicModel,
    PublicOverviewReply,
    PublicProblem,
    PublicSession,
    PublicSessionStatus,
    PublicTracePolicy,
    PublicTurnReply,
    PublicWarning,
)

SUMMARY_HEADER = "X-Search-Summary"
TURN_STATUS_HEADER = "X-Search-Turn-Status"

PUBLIC_RESPONSES: dict[str, type[PublicModel]] = {
    "health": PublicHealth,
    "access": PublicAccess,
    "error": PublicProblem,
    "session": PublicSession,
    "sessionStatus": PublicSessionStatus,
    "extension": PublicExtensionReply,
    "committed": PublicCommittedTurn,
    "tracePolicy": PublicTracePolicy,
    "turn": PublicTurnReply,
    "overview": PublicOverviewReply,
}
_HEADERS = {
    "allow",
    "cache-control",
    "content-type",
    "retry-after",
    "vary",
    "www-authenticate",
    QUOTA_REFUND.lower(),
    CHARGED_HEADER.lower(),
    TURN_STATUS_HEADER.lower(),
    SUMMARY_HEADER.lower(),
}
_WARNINGS = dict.fromkeys(
    (
        "general_order",
        "rerank_busy",
        "rerank_timeout",
        "rerank_unavailable",
    ),
    "rerank_fallback",
) | {code: code for code in get_args(PublicWarning)}


def public_reply(name: str, value: Mapping[str, Any]):
    """Serialize only the selected model's public fields."""
    return (
        PUBLIC_RESPONSES[name]
        .model_validate(value)
        .model_dump(mode="json", exclude_unset=True)
    )


def filter_headers(headers: ResponseHeaders | MutableMapping[str, str]):
    """Keep browser HTTP metadata and the entrance's quota-refund proof."""
    for name in list(headers):
        if name.lower() not in _HEADERS:
            del headers[name]


def data_version(manifest: object, key: str):
    """Identify one catalog under the site's private service key."""
    if not isinstance(manifest, str) or not SHA256_RE.fullmatch(manifest):
        return None
    return (
        "data-"
        + hmac.digest(
            bytes.fromhex(key),
            b"depositar-public-data-v1:" + manifest.encode("ascii"),
            "sha256",
        ).hex()[:24]
    )


def _browser_search(search: dict[str, Any], key_file: Path):
    search = search.copy()
    # Older committed replies can contain the full private result.
    catalog = search.get("catalog_manifest_sha256")
    search.pop("data_version", None)
    try:
        version = data_version(catalog, read_secret(key_file))
    except (OSError, ValueError):
        version = None
    if version is not None:
        search["data_version"] = version
    search["warnings"] = list(
        dict.fromkeys(
            _WARNINGS[warning]
            for warning in search.get("warnings", [])
            if isinstance(warning, str) and warning in _WARNINGS
        )
    )
    return search


def _browser_notices(result: dict[str, Any]):
    details = result.pop("notice_details", None) or {}
    for name in ("message", "followup_notice"):
        if name in result:
            if name == "message" and result.get("reason") in {
                "off_topic",
                "unsafe",
            }:
                result[name] = {
                    "code": result["reason"],
                    "params": {},
                    "text": result[name],
                }
            else:
                result[name] = details.get(name) or {"text": result[name]}
    if "notices" in result:
        result["notices"] = details.get(
            "notices", [{"text": text} for text in result["notices"]]
        )


def browser_turn(value: Mapping[str, Any], key_file: Path):
    """Project a live or recovered reply without mutating its stored result."""
    result = value["result"].copy()
    _browser_notices(result)
    search = result.get("search")
    if isinstance(search, dict):
        result["search"] = _browser_search(search, key_file)
    return public_reply("turn", {**value, "result": result})
