"""Strict catalog result validation and server-owned dataset cards."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional

from depositarai.api.shared.catalog_limits import MAX_RETRIEVED
from depositarai.catalog import spatial
from depositarai.catalog.choices import CHOICES
from depositarai.catalog.formats import format_labels
from depositarai.catalog.licences import card_licence
from depositarai.catalog.policy import INFERRED_LANGUAGES, SHA256_RE
from depositarai.catalog.public_values import link_labels, with_gaps
from depositarai.catalog.query import normalize_query
from depositarai.catalog.resources import (
    card_resources,
    is_dataset_url,
    publisher_url,
)
from depositarai.catalog.shortening import cut_text
from depositarai.ckan_ids import CKAN_UUID
from depositarai.conditions.predicates import condition_fields, time_relation
from depositarai.serialization import mutable_json

from .card_fields import (
    bounded_text,
    card_coverage,
    validate_card_licence,
    validate_card_presentation,
    validate_published_languages,
    validate_temporal_coverage,
)
from .card_presentation import card_presentation
from .card_text import (
    add_row_descriptions,
    first_format_match,
    shown_excerpt,
)
from .file_years import card_time, period_links

if TYPE_CHECKING:
    from .schemas import PlaceRelation

TOP_K = 5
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
# Keep the published ranking value for existing API and trace consumers.
RANKING = "opensearch-haystack-rrf"
SEARCHERS = {
    "lexical": "opensearch-bm25",
    "vector": "opensearch-knn",
    "exact": "opensearch-exact",
}
MAX_SNIPPET_CHARS = 2_000
_MAX_SNIPPET_SOURCE_CHARS = 4 * MAX_SNIPPET_CHARS

_MARKDOWN_HEADING = re.compile(
    r"(?m)^\s{0,3}#{1,6}[ \t]*(?=(?:\*{1,3}|_{1,3})?\w)"
    r"|(?<=\s)#{2,6}(?=\s)"
)
_MARKDOWN_EMPHASIS = re.compile(
    r"(?<!\w)(\*{1,3}|_{1,3}|~~|`)(?=\S)(.{0,255}?\S)\1(?!\w)"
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
        "licence",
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


def _copy_catalog_context(row: Mapping[str, Any]):
    try:
        context = {
            "licence": validate_card_licence(row["licence"]),
            "temporal_coverage": validate_temporal_coverage(
                row["temporal_coverage"]
            ),
            "resource_context": card_resources(row["resource_context"]),
        }
        if "language" in row:
            context["language"] = validate_published_languages(row["language"])
        if "citation" in row:
            # The fixture reader also runs without third-party packages.
            from .schemas import Citation

            context["citation"] = Citation.model_validate(
                row["citation"]
            ).model_dump()
        if "presentation" in row:
            context["presentation"] = validate_card_presentation(
                row["presentation"]
            )
        if "format_match" in row:
            from .schemas import FormatMatch

            context["format_match"] = FormatMatch.model_validate(
                row["format_match"]
            ).model_dump()
    except ValueError:
        raise ResultError("invalid catalog context") from None
    else:
        return context


def _inferred_language(row: Mapping[str, Any]):
    if "inferred_language" not in row:
        return {}
    inferred = row["inferred_language"]
    if inferred not in INFERRED_LANGUAGES:
        raise ResultError("invalid inferred language")
    return {"inferred_language": inferred}


def validate_result(row: Any) -> dict[str, Any]:
    if (
        type(row) is not dict
        or set(row)
        - {
            "language",
            "inferred_language",
            "presentation",
            "citation",
            "format_match",
        }
        != _RESULT_FIELDS
    ):
        raise ResultError("invalid retrieval result")
    _inferred_language(row)
    if (
        type(row.get("dataset_id")) is not str
        or CKAN_UUID.fullmatch(row["dataset_id"]) is None
        or not is_dataset_url(row.get("url"), row.get("name"))
        or not _exact_int(row.get("resource_count"), 0, 100_000)
        or not _positive_score(row.get("rank_fusion_score"))
    ):
        raise ResultError("invalid retrieval result value")

    for field in ("tags", "groups", "resource_formats", "searchers"):
        items = row.get(field)
        maximum_items = RESULT_ARRAY_LIMITS.get(field, len(SEARCHERS))
        if (
            type(items) is not list
            or len(items) > maximum_items
            or not all(
                bounded_text(item, MAX_RESULT_ITEM_CHARS) for item in items
            )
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
        for field, maximum in RESULT_TEXT_LIMITS.items()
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
        or SHA256_RE.fullmatch(report["manifest_sha256"]) is None
        or type(query_sha256) is not str
        or query_sha256 != expected_query_sha256
        or SHA256_RE.fullmatch(query_sha256) is None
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


def card_snippet(notes: str, title: str = "") -> dict[str, str | bool]:
    text = _MARKDOWN_HEADING.sub("", notes[:_MAX_SNIPPET_SOURCE_CHARS])
    text = link_labels(text)
    text = _MARKDOWN_EMPHASIS.sub(r"\2", text).strip()
    text = re.sub(r" {2,}", " ", text)
    if (
        len(text) <= MAX_SNIPPET_CHARS
        and len(notes) <= _MAX_SNIPPET_SOURCE_CHARS
    ):
        if title and text.rstrip(".。") == title.rstrip(".。"):
            text = ""
        return {"snippet": text}
    cut = cut_text(text, MAX_SNIPPET_CHARS - 1)
    return {"snippet": cut + "…", "snippet_truncated": True}


def _card(row: Mapping[str, Any], rank: int) -> dict[str, Any]:
    card = {
        "rank": rank,
        "dataset_id": row["dataset_id"],
        "title": row["title"],
        "url": row["url"],
        **card_snippet(row["notes"], row["title"]),
        "organization_title": row["organization_title"],
        "licence": validate_card_licence(row["licence"]),
        "file_count": row["resource_count"],
        "resource_formats": list(row["resource_formats"]),
        "metadata_modified": row["metadata_modified"],
        "temporal_coverage": dict(row["temporal_coverage"]),
        **_inferred_language(row),
        "resource_context": card_resources(row["resource_context"]),
    }
    for file in card["resource_context"]:
        file["columns"] = list(map(with_gaps, file["columns"]))
        file["excerpt"] = shown_excerpt(file["excerpt"])
    if languages := row.get("language"):
        card["language"] = list(languages)
    if citation := row.get("citation"):
        card["citation"] = dict(citation)
    if presentation := row.get("presentation"):
        card["presentation"] = validate_card_presentation(presentation)
    if match := row.get("format_match"):
        card["format_match"] = dict(match)
    return card


# The publisher gave the other locations.
_AREA_SOURCES = {"file_coordinates": "files", "inferred_region": "text"}


def add_card_facts(
    card: dict[str, Any],
    row: Mapping[str, Any],
    metadata: Mapping[str, Any],
    place: str | None = None,
    interval: tuple[int, int] | None = None,
):
    """Add what the catalog has found out about the dataset of this row."""
    if access := metadata.get("inferred_file_access"):
        card["file_access"] = access
    _add_area(card, metadata)
    if relation := place_relation(metadata, place):
        card["place_relation"] = relation
    if notes := _notes(metadata, row["organization_name"]):
        card["notes"] = notes
    if interval and (
        links := period_links(
            card["resource_context"], row["metadata_modified"], interval
        )
    ):
        card["matched_resources"] = links


def label_period(card: dict[str, Any], asked: Mapping[str, Any] | None):
    """Describe a confirmed overlap on ranked and directly selected cards."""
    if (
        asked
        and card["condition_parts"].get("time") == "match"
        and (relation := time_relation(card["temporal_coverage"], asked))
    ):
        card["time_relation"] = relation


def coverage_counties(metadata: Mapping[str, Any]) -> list[str] | None:
    """Return the counties on a card.

    None means unknown. An empty list means a mapped area without a county,
    for example at sea.
    """
    extent = metadata.get("extent", spatial.UNKNOWN)
    if extent["provenance"] != "unknown":
        return sorted({code[:5] for code in extent["codes"]})
    if county := metadata.get("inferred_county"):
        return [county]
    return None


def place_relation(
    metadata: Mapping[str, Any], place: str | None
) -> PlaceRelation | None:
    """Describe a town search without disclosing a dataset's coordinates."""
    kind, _, code = (place or "").partition(":")
    if kind not in {"county", "near", "prefer"} or len(code) != 8:
        return None
    if kind == "near":
        from depositarai.catalog.regions import current_place_code

        code = current_place_code(code)
    neighbors = spatial.areas()[code][1] if kind == "near" else ()
    extent = metadata.get("extent", spatial.UNKNOWN)
    if extent["provenance"] == "unknown":
        county = metadata.get("inferred_county")
        if not county:
            return "unknown"
        if any(town.startswith(county) for town in (code, *neighbors)):
            return "county_only"
        return "outside"
    codes = extent["codes"]
    if code in codes:
        return "town"
    if not set(codes).isdisjoint(neighbors):
        return "nearby"
    return "outside"


def _add_area(card: dict[str, Any], metadata: Mapping[str, Any]):
    counties = coverage_counties(metadata)
    if counties is None:
        return
    card["coverage_counties"] = counties
    extent = metadata.get("extent", spatial.UNKNOWN)
    if extent["provenance"] != "unknown":
        if source := _AREA_SOURCES.get(extent["provenance"]):
            card["coverage_source"] = source
    else:
        card["coverage_source"] = "text"


def _notes(metadata: Mapping[str, Any], publisher: str):
    """Name the values about which the table of choices has a text.

    :param publisher: The name of the publisher in its address on the source
        site, or an empty text.
    """
    notes = []
    for choice in CHOICES:
        for value in choice.values(metadata):
            if value in choice.on_card:
                note = {"condition": choice.name, "value": value}
                asks = value in choice.ask_publisher
                if asks and (url := publisher_url(publisher)):
                    note["url"] = url
                notes.append(note)
    return notes


def card_fields(
    document: Mapping[str, Any],
    metadata: Mapping[str, Any],
    display: Mapping[str, Any] | None,
    *,
    wanted_formats: set[str] | None,
    interval: tuple[int, int] | None,
    topic: str = "",
):
    """Return what a card shows beyond the text of the source record."""
    projected = condition_fields(metadata)
    time = card_time(projected, interval, metadata.get("file_years", ()))
    fields = {
        "resource_formats": format_labels(document, metadata),
        "licence": card_licence(document, metadata),
        "temporal_coverage": card_coverage(metadata, projected=projected),
        "language": list(metadata.get("language", ())),
        "resource_context": mutable_json(document["resource_context"]),
    }
    if inferred := metadata.get("inferred_language"):
        fields["inferred_language"] = inferred
    if display:
        if wanted_formats and (
            match := first_format_match(
                metadata, display["resources"], wanted_formats
            )
        ):
            fields["format_match"] = match
        add_row_descriptions(fields["resource_context"], display["resources"])
        if presentation := card_presentation(
            document,
            display,
            fields["temporal_coverage"],
            topic=topic,
            wanted_formats=wanted_formats,
            time=time,
            evidence=metadata.get("resource_evidence", ()),
        ):
            fields["presentation"] = presentation
    elif time.outside_coverage:
        fields["presentation"] = {"filename_years": time.outside_coverage}
    return fields


def catalog_card(
    document: Mapping[str, Any],
    metadata: Mapping[str, Any],
    rank: int,
    *,
    display: Mapping[str, Any] | None = None,
    wanted_formats: set[str] | None = None,
    interval: tuple[int, int] | None = None,
    place: str | None = None,
):
    """Render a directly selected sealed record in the normal card shape."""
    fields = card_fields(
        document,
        metadata,
        display,
        wanted_formats=wanted_formats,
        interval=interval,
    )
    row = {**document, **fields}
    card = _card(row, rank)
    add_card_facts(card, row, metadata, place, interval)
    return card


@dataclass(frozen=True)
class ValidatedSearch:
    """Catalog rows checked against the request and the sealed catalog."""

    rows: tuple[Mapping[str, Any], ...]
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
    ) -> ValidatedSearch:
        digest = hashlib.sha256(
            normalize_query(query).encode("utf-8")
        ).hexdigest()
        return cls(
            tuple(
                _validated_rows(
                    report, digest, conditions, manifest_sha256, maximum
                )
            ),
            report.get("vector_fallback", False),
        )

    def cards(self) -> list[dict[str, Any]]:
        return [_card(row, rank) for rank, row in enumerate(self.rows, 1)]
