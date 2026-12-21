"""Strict catalog result validation and server-owned dataset cards."""

from __future__ import annotations

import hashlib
import math
import re
import urllib.parse
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Tuple

from search.catalog import spatial
from search.catalog.codec import _json_wire_copy
from search.catalog.policy import INFERRED_LANGUAGES
from search.catalog.query import MAX_TOP_K, normalize_query
from search.catalog.resources import validate_resource_context

from .metadata import (
    bounded_text,
    card_coverage,
    validate_card_presentation,
    validate_published_languages,
    validate_temporal_coverage,
)

TOP_K = 5
# Keep the published ranking value for existing API and trace consumers.
RANKING = "opensearch-haystack-rrf"
SEARCHERS = {
    "lexical": "opensearch-bm25",
    "vector": "opensearch-knn",
    "exact": "opensearch-exact",
}
# The most candidates one search retrieves for ranking: twice the cards it
# can return, so the hits of both index branches can reach the reranker.
MAX_RETRIEVED = 2 * MAX_TOP_K


MAX_SNIPPET_CHARS = 2_000
_MAX_SNIPPET_SOURCE_CHARS = 4 * MAX_SNIPPET_CHARS

_MARKDOWN_HEADING = re.compile(r"(?m)^\s{0,3}#{1,6}[ \t]*(?=\w)")
_MARKDOWN_LINK = re.compile(r"!?(?<!\\)\[([^\[\]\n]+)\]\([^()\n]+\)")
_MARKDOWN_EMPHASIS = re.compile(
    r"(?<!\w)(\*{1,3}|_{1,3}|~~|`)(?=\S)(.{1,256}?)(?<=\S)\1(?!\w)"
)


_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


_DATASET_ID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)


METADATA_FIELDS = (
    "dataset_id",
    "name",
    "title",
    "url",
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
)
_RESULT_FIELDS = frozenset(
    (
        *METADATA_FIELDS,
        "temporal_coverage",
        "resource_context",
        "rank_fusion_score",
        "searchers",
    )
)


_RETRIEVAL_FIELDS = frozenset(
    {
        "manifest_sha256",
        "query_sha256",
        "conditions",
        "ranking",
        "results",
    }
)


_RESULT_TEXT_LIMITS = {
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


_RESULT_ARRAY_LIMITS = {"tags": 128, "groups": 64, "resource_formats": 256}


class ResultError(ValueError):
    """An injected adapter returned data outside its exact boundary."""


def _exact_int(value: Any, minimum: int, maximum: int) -> bool:
    return type(value) is int and minimum <= value <= maximum


def _positive_score(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        converted = float(value)
    except (OverflowError, TypeError, ValueError):
        return False
    return math.isfinite(converted) and converted > 0


def _canonical_dataset_url(value: Any, slug: Any) -> bool:
    if (
        not bounded_text(value, 4_096)
        or not bounded_text(slug, 256)
        or not slug
        or slug in (".", "..")
        or "@" in slug
    ):
        return False
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
        canonical_path = "/dataset/" + urllib.parse.quote(slug, safe="")
    except (TypeError, ValueError, UnicodeError):
        return False
    return (
        parsed.scheme == "https"
        and parsed.netloc == "data.depositar.io"
        and parsed.hostname == "data.depositar.io"
        and port is None
        and parsed.username is None
        and parsed.password is None
        and not parsed.query
        and not parsed.fragment
        and parsed.path == canonical_path
        and value == "https://data.depositar.io" + canonical_path
    )


def _copy_catalog_context(row):
    try:
        context = {
            "temporal_coverage": validate_temporal_coverage(
                row["temporal_coverage"]
            ),
            "resource_context": validate_resource_context(
                row["resource_context"]
            ),
        }
        if "language" in row:
            context["language"] = validate_published_languages(row["language"])
        if "presentation" in row:
            context["presentation"] = validate_card_presentation(
                row["presentation"]
            )
        return context
    except ValueError:
        raise ResultError("invalid catalog context") from None


def _inferred_language(row):
    if "inferred_language" not in row:
        return {}
    inferred = row["inferred_language"]
    if inferred not in INFERRED_LANGUAGES:
        raise ResultError("invalid inferred language")
    return {"inferred_language": inferred}


def validate_result(row: Any) -> dict[str, Any]:
    if (
        type(row) is not dict
        or set(row) - {"language", "inferred_language", "presentation"}
        != _RESULT_FIELDS
    ):
        raise ResultError("invalid retrieval result")
    _inferred_language(row)
    if (
        type(row.get("dataset_id")) is not str
        or _DATASET_ID_RE.fullmatch(row["dataset_id"]) is None
        or not _canonical_dataset_url(row.get("url"), row.get("name"))
        or not _exact_int(row.get("resource_count"), 0, 100_000)
        or not _positive_score(row.get("rank_fusion_score"))
    ):
        raise ResultError("invalid retrieval result value")

    for field in ("tags", "groups", "resource_formats", "searchers"):
        items = row.get(field)
        maximum_items = _RESULT_ARRAY_LIMITS.get(field, len(SEARCHERS))
        if (
            type(items) is not list
            or len(items) > maximum_items
            or not all(bounded_text(item, 1_024) for item in items)
            or len(items) != len(set(items))
        ):
            raise ResultError("invalid retrieval result array")
    searchers = row["searchers"]
    if not searchers or searchers != [
        label for label in SEARCHERS.values() if label in searchers
    ]:
        raise ResultError("invalid retrieval provenance")

    if not all(
        bounded_text(row.get(field), maximum)
        for field, maximum in _RESULT_TEXT_LIMITS.items()
    ):
        raise ResultError("invalid retrieval text")

    # Copy every nested collection before an injected adapter can mutate it.
    copied = {**row, **_copy_catalog_context(row)}
    if any(
        context["url"] != row["url"] + "/resource/" + context["resource_id"]
        for context in copied["resource_context"]
    ):
        raise ResultError("resource context dataset mismatch")
    for field in ("tags", "groups", "resource_formats", "searchers"):
        copied[field] = list(row[field])
    return copied


def _validated_rows(
    report: Any,
    expected_query_sha256: str,
    conditions: dict[str, Any],
    manifest_sha256: str,
    maximum: int,
) -> list[dict[str, Any]]:
    if not _exact_int(maximum, 1, MAX_RETRIEVED):
        raise ResultError("invalid candidate bound")
    if type(report) is not dict or set(report) - {"vector_fallback"} != (
        _RETRIEVAL_FIELDS
    ):
        raise ResultError("invalid retrieval envelope")
    if report.get("vector_fallback", True) is not True:
        raise ResultError("invalid vector fallback")
    results = report.get("results")
    query_sha256 = report.get("query_sha256")
    if (
        type(report.get("manifest_sha256")) is not str
        or report["manifest_sha256"] != manifest_sha256
        or _HEX64_RE.fullmatch(report["manifest_sha256"]) is None
        or type(query_sha256) is not str
        or query_sha256 != expected_query_sha256
        or _HEX64_RE.fullmatch(query_sha256) is None
        or type(report.get("conditions")) is not dict
        or report["conditions"] != conditions
        or type(report.get("ranking")) is not str
        or report.get("ranking") != RANKING
        or type(results) is not list
        or len(results) > maximum
    ):
        raise ResultError("invalid retrieval envelope value")

    copied: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    previous_score: Optional[float] = None
    for raw in results:
        row = validate_result(raw)
        dataset_id = row["dataset_id"]
        url = row["url"]
        score = float(row["rank_fusion_score"])
        if (
            dataset_id in seen_ids
            or url in seen_urls
            or (previous_score is not None and score > previous_score)
        ):
            raise ResultError("duplicate or unordered retrieval result")
        seen_ids.add(dataset_id)
        seen_urls.add(url)
        previous_score = score
        copied.append(row)
    return copied


def _card_snippet(notes: str) -> str:
    text = _MARKDOWN_HEADING.sub("", notes[:_MAX_SNIPPET_SOURCE_CHARS])
    text = _MARKDOWN_LINK.sub(r"\1", text)
    text = _MARKDOWN_EMPHASIS.sub(r"\2", text).strip()
    if (
        len(text) <= MAX_SNIPPET_CHARS
        and len(notes) <= _MAX_SNIPPET_SOURCE_CHARS
    ):
        return text
    cut = text[: MAX_SNIPPET_CHARS - 1]
    if re.fullmatch(r"[a-zA-Z0-9]{2}", text[len(cut) - 1 : len(cut) + 1]):
        cut = re.sub(r"(?<=\s)[a-zA-Z0-9]{1,32}$", "", cut)
    return cut.rstrip() + "…"


def _card(row: Mapping[str, Any], rank: int) -> dict[str, Any]:
    card = {
        "rank": rank,
        "dataset_id": row["dataset_id"],
        "title": row["title"],
        "url": row["url"],
        "snippet": _card_snippet(row["notes"]),
        "organization_title": row["organization_title"],
        "resource_formats": list(row["resource_formats"]),
        "metadata_modified": row["metadata_modified"],
        "temporal_coverage": dict(row["temporal_coverage"]),
        **_inferred_language(row),
        "resource_context": validate_resource_context(row["resource_context"]),
    }
    if languages := row.get("language"):
        card["language"] = list(languages)
    if presentation := row.get("presentation"):
        card["presentation"] = validate_card_presentation(presentation)
    return card


def add_card_area(card, metadata):
    """Expose county identifiers from the verified catalog extent."""
    extent = metadata.get("extent", spatial.UNKNOWN)
    if extent["provenance"] != "unknown":
        card["coverage_counties"] = sorted(
            {code[:5] for code in extent["codes"]}
        )
    elif county := metadata.get("inferred_county"):
        card["coverage_counties"] = [county]


def catalog_card(document, metadata, rank):
    """Render a directly selected sealed record in the normal card shape."""
    row = {
        **document,
        "temporal_coverage": card_coverage(metadata),
        "language": list(metadata.get("language", ())),
        "resource_context": _json_wire_copy(document["resource_context"]),
    }
    if inferred := metadata.get("inferred_language"):
        row["inferred_language"] = inferred
    card = _card(row, rank)
    add_card_area(card, metadata)
    return card


@dataclass(frozen=True)
class ValidatedSearch:
    """Validated catalog rows and their canonical query identity."""

    rows: Tuple[Mapping[str, Any], ...]
    query_sha256: str
    vector_fallback: bool = False

    @classmethod
    def from_report(
        cls,
        query: str,
        report: Mapping[str, Any],
        *,
        conditions: dict[str, Any],
        manifest_sha256: str,
        maximum: int = TOP_K,
    ) -> "ValidatedSearch":
        digest = hashlib.sha256(
            normalize_query(query).encode("utf-8")
        ).hexdigest()
        return cls(
            tuple(
                _validated_rows(
                    report, digest, conditions, manifest_sha256, maximum
                )
            ),
            digest,
            report.get("vector_fallback", False),
        )

    def cards(self) -> list[dict[str, Any]]:
        return [_card(row, rank) for rank, row in enumerate(self.rows, 1)]
