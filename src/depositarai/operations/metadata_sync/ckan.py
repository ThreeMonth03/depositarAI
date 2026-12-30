"""Construct CKAN actions and translate the public fields of their records."""

from __future__ import annotations

import ssl
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from depositarai.catalog import metadata
from depositarai.catalog.build.codec import strict_json
from depositarai.ckan_ids import CKAN_UUID
from depositarai.site import SITE, has_value, original_has_value

from . import transport
from .errors import MetadataSourceError

ENDPOINT = SITE.address + "/api/3/action/package_search"
REQUEST_TIMEOUT_SECONDS = 60
# CKAN itself has no rule for this field, so some sites write one language as
# plain text. It is then read as if site.fields had the line for it.
_LANGUAGE = replace(SITE, fields={"language": "language"})


def page_request(after_id: str | None, rows: int, *, only_id: bool = False):
    params: dict[str, str | int] = {
        "include_private": "false",
        "sort": "id asc",
        "rows": rows,
    }
    # The previous page's validated CKAN UUID is a Solr range literal.
    after = after_id and f"id:{{{after_id} TO *]"
    if conditions := [part for part in (SITE.filter, after) if part]:
        params["fq"] = " AND ".join(conditions)
    if only_id:
        params["fl"] = "id"
    return _action_request(ENDPOINT, params)


def _action_request(endpoint: str, params: Mapping[str, str | int]):
    query = urllib.parse.urlencode(params)
    return transport.request_for(endpoint + "?" + query, "application/json")


def fetch_page(
    after_id: str | None, rows: int, deadline: float, *, only_id: bool = False
):
    return _fetch_result(
        page_request(after_id, rows, only_id=only_id), deadline
    )


def public_record(record: Any, losses: dict[str, set[str]] | None = None):
    # Mapped fields such as resources.language must see the same files
    # as the catalog, including during admission and reconciliation.
    if not isinstance(record, dict):
        return record
    original = metadata.public_package(record)
    mapped = SITE.translate(original)
    if isinstance(mapped.get("language"), str):
        mapped = _LANGUAGE.translate(mapped)
    if losses is not None and isinstance(identifier := record.get("id"), str):
        lost = {
            field
            for field in SITE.fields
            if not has_value(mapped.get(field))
            and original_has_value(field, original.get(field))
        }
        if lost:
            losses[identifier] = lost
    return mapped


def fetch_package(identifier: str, deadline: float):
    endpoint = ENDPOINT.rsplit("/", 1)[0] + "/package_show"
    request = _action_request(endpoint, {"id": identifier})
    return public_record(_fetch_result(request, deadline))


def outside_filter(identifier: str, deadline: float):
    """Check a public dataset against the site's filter by ID."""
    if not SITE.filter or not CKAN_UUID.fullmatch(identifier):
        return False
    request = _action_request(
        ENDPOINT,
        {
            "include_private": "false",
            "rows": 1,
            "fl": "id",
            "fq": f"{SITE.filter} AND id:{identifier}",
        },
    )
    page = _fetch_result(request, deadline)
    count = page.get("count")
    return type(count) is int and count == 0 and page.get("results") == []


def _fetch_result(request: urllib.request.Request, deadline: float):
    remaining = transport.remaining_time(deadline)
    request_deadline = deadline - max(0, remaining - REQUEST_TIMEOUT_SECONDS)
    try:
        raw = transport.read_page(request, request_deadline)
    except ssl.SSLCertVerificationError:
        raise MetadataSourceError(
            "CKAN certificate verification failed",
            code="source_tls_certificate",
        ) from None
    return decode_page(raw)


def decode_page(raw: bytes | bytearray):
    try:
        payload = strict_json(bytes(raw))
    except ValueError:
        raise MetadataSourceError(
            "invalid CKAN JSON", code="source_json_invalid"
        ) from None
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise MetadataSourceError(
            "CKAN action failed", code="source_action_failed"
        )
    result = payload.get("result")
    if not isinstance(result, dict):
        raise MetadataSourceError(
            "CKAN returned an invalid page", code="source_page_invalid"
        )
    return result
