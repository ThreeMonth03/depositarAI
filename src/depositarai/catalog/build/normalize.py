"""Shape offline resource enrichment and allowlisted Fess documents."""

import re
import unicodedata
from collections.abc import Iterable, Mapping, MutableMapping, Sequence
from itertools import chain
from typing import Any

from depositarai.catalog import formats, layout, provenance
from depositarai.catalog import resources as resource_contract
from depositarai.catalog.metadata import (
    _WHITESPACE_RE,
    STRING_LIMITS,
    _clean_text,
    _increment,
    _unique_names,
    join_cjk_file_text,
)
from depositarai.catalog.policy import (
    CATALOG_LABEL,
    CATALOG_SEARCH_ROLE,
    CATALOG_VIRTUAL_HOST,
    inferred_region_text,
)

from . import policy

# Scrub each complete at-sign token; varied public text must not leak
# email-like addresses.
_EMAIL_TOKEN_RE = re.compile(r"(?<!\S)\S*@\S*")
# Allow headroom for whitespace and email substitutions while capping the
# text we assemble and scan for each projected field.
_MAX_JOIN_CHARS = 512_000


def _redact_emails(value: str, counters: MutableMapping[str, Any]) -> str:
    redacted, count = _EMAIL_TOKEN_RE.subn("[email removed]", value)
    if count:
        _increment(counters, "fess_email_addresses_redacted", count)
    if "@" in redacted:
        raise AssertionError("Fess email-like token escaped redaction")
    return redacted


def _bound_fess_text(
    value: str,
    limit_name: str,
    counters: MutableMapping[str, Any],
    counter_name: str,
    *,
    clipped: bool = False,
) -> str:
    limit = STRING_LIMITS[limit_name]
    if clipped or len(value) > limit:
        marker = "...[truncated]"
        value = value[: limit - len(marker)] + marker
        _increment(counters, counter_name)
    return value


def _redacted_fess_text(
    value: str,
    limit_name: str,
    counters: MutableMapping[str, Any],
    counter_name: str = "fess_fields_truncated_after_redaction",
) -> str:
    # Redact before applying the final Fess field limit.  The replacement is
    # intentionally longer than some matched tokens, so bounding first could
    # both overrun the loader contract and cut an address into an evasion.
    return _bound_fess_text(
        _redact_emails(value, counters), limit_name, counters, counter_name
    )


def _bounded_join(
    values: Iterable[str],
    limit_name: str,
    counters: MutableMapping[str, Any],
    counter_name: str,
) -> str:
    parts = []
    remaining = _MAX_JOIN_CHARS
    clipped = False
    for value in filter(None, values):
        remaining = max(0, remaining - bool(parts))
        if len(value) > remaining:
            # Never expose a partial token, which may contain an at-sign
            # just beyond the work limit.
            end = remaining
            while end > 0 and not value[end].isspace():
                end -= 1
            if end:
                parts.append(value[:end])
            clipped = True
            break
        parts.append(value)
        remaining -= len(value)
    joined = _WHITESPACE_RE.sub(" ", " ".join(parts)).strip()
    return _bound_fess_text(
        _redact_emails(joined, counters),
        limit_name,
        counters,
        counter_name,
        clipped=clipped,
    )


def _visible_columns(names: list[str]) -> tuple[list[str], list[int]]:
    """Reserve the last three usable names before spending the head budget."""
    named = [(i, name) for i, name in enumerate(names, 1) if name]
    tail = named[-3:]
    room = resource_contract.MAX_COLUMN_TOTAL_CHARS - sum(
        len(name) for _, name in tail
    )
    head = []
    for position, name in named[:-3]:
        if (
            len(head) + len(tail) == resource_contract.MAX_COLUMNS
            or len(name) > room
        ):
            break
        head.append((position, name))
        room -= len(name)
    visible = head + tail
    return [name for _, name in visible], [i for i, _ in visible]


def resource_profile_content(
    file_format: object,
    *,
    name: str,
    columns: list[str],
    text: str,
    counters: MutableMapping[str, Any],
) -> dict[str, Any]:
    """Return bounded public content; empty text lets callers skip unusable
    profiles."""

    if file_format not in ("CSV", "PDF") or not isinstance(columns, list):
        raise policy.BundleError("resource profile content is malformed")
    truncated = len(columns) > resource_contract.MAX_COLUMNS

    def public_text(
        value: Any, limit_name: str, field: str, *, join_cjk: bool = False
    ) -> str:
        nonlocal truncated
        before = counters.get("truncated_fields", 0) + counters.get(
            "fess_fields_truncated_after_redaction", 0
        )
        result = _redacted_fess_text(
            _clean_text(value, limit_name, counters, field, join_cjk=join_cjk),
            limit_name,
            counters,
        )
        after = counters.get("truncated_fields", 0) + counters.get(
            "fess_fields_truncated_after_redaction", 0
        )
        truncated = truncated or after != before
        return result

    public_name = public_text(
        name, "resource_context_name", "resource context name"
    )
    cleaned = [
        public_text(
            column,
            "resource_context_column",
            "resource context column",
            join_cjk=True,
        )
        for column in columns[: resource_contract.MAX_CSV_COLUMNS]
    ]
    bounded_columns, positions = _visible_columns(cleaned)
    truncated |= len(bounded_columns) != len(columns)
    index_text = (
        " ".join(bounded_columns)
        if file_format == "CSV"
        else public_text(
            text,
            "resource_context_index_text",
            "resource context index text",
            join_cjk=True,
        )
    )
    return {
        "name": public_name,
        "columns": bounded_columns,
        "positions": positions,
        "index_text": index_text,
        "excerpt": ""
        if file_format == "CSV"
        else index_text[: resource_contract.MAX_EXCERPT_CHARS],
        "truncated": truncated,
    }


def csv_evidence(
    report: Mapping[str, Any], content: Mapping[str, Any]
) -> dict[str, Any]:
    """Keep the reading with the private digest and project safe settings."""
    if "csv_read" not in report:
        return {}
    facts = dict(report["csv_read"])
    del facts["input_sha256"]
    return {
        "private": {"csv_read": report["csv_read"]},
        "context": {
            "csv_layout": {**facts, "positions": content["positions"]}
        },
    }


def _clean_enrichment_entry(
    entry: Any, counters: MutableMapping[str, Any]
) -> dict[str, Any]:
    """Copy and clean one profile entry before collection validation."""
    if not isinstance(entry, Mapping) or not isinstance(
        entry.get("context"), Mapping
    ):
        raise policy.BundleError("resource context entry is malformed")
    result = dict(entry)
    context = dict(entry["context"])
    content = resource_profile_content(
        context.get("format"),
        name=context.get("name", ""),
        columns=context.get("columns", []),
        text=result.get("index_text", ""),
        counters=counters,
    )
    for field in ("name", "columns", "excerpt"):
        if field in context:
            context[field] = content[field]
    if "index_text" in result:
        result["index_text"] = content["index_text"]
    if "truncated" in result and type(result["truncated"]) is bool:
        result["truncated"] = result["truncated"] or content["truncated"]
    result["context"] = context
    return result


def _join_sealed_file_text(entry: dict[str, Any]) -> None:
    """Normalize a validated copy without reinterpreting sealed HTML."""
    context = entry["context"]
    if context["format"] == "CSV":
        context["columns"] = [
            unicodedata.normalize("NFKC", join_cjk_file_text(column))
            for column in context["columns"]
        ]
        entry["index_text"] = " ".join(context["columns"])
    else:
        text = unicodedata.normalize(
            "NFKC", join_cjk_file_text(entry["index_text"])
        )
        entry["index_text"] = text
        context["excerpt"] = text[: resource_contract.MAX_EXCERPT_CHARS]


def resource_enrichment(
    corpus: Mapping[str, Any],
    entries: Sequence[Mapping[str, Any]],
    counters: MutableMapping[str, Any],
    *,
    sealed: bool = False,
) -> list[dict[str, Any]]:
    """Validate profiles and bind them to normalized dataset resources."""

    if not isinstance(entries, (list, tuple)):
        raise policy.BundleError("resource context must be an array")
    if len(entries) > resource_contract.MAX_RESOURCES:
        raise policy.BundleError("resource context exceeds its resource limit")
    # Text sanitation can decode another layer of HTML entities on a second
    # pass. Preserve the sealed bytes when the routed bundle verified them.
    if sealed:
        prepared = list(entries)
    else:
        prepared = [
            _clean_enrichment_entry(entry, counters) for entry in entries
        ]
        prepared.sort(
            key=lambda item: (
                item["context"].get("resource_id")
                if isinstance(item["context"].get("resource_id"), str)
                else ""
            )
        )
    try:
        validated = provenance.validate_enrichment_resources(prepared)
    except ValueError as exc:
        raise policy.BundleError(
            "resource enrichment is invalid: %s" % exc
        ) from exc
    resources_by_id = {item["id"]: item for item in corpus["resources"]}
    for entry in validated:
        context = entry["context"]
        resource = resources_by_id.get(context["resource_id"])
        if (
            resource is None
            or resource["format"].upper() != context["format"]
            or context["url"]
            != resource_contract.resource_url(
                corpus["url"], context["resource_id"]
            )
        ):
            raise policy.BundleError(
                "resource context does not match its dataset resource"
            )
        if sealed:
            _join_sealed_file_text(entry)
    return validated


def _display_formats(
    resources: Sequence[Mapping[str, Any]],
    enrichment: Sequence[Mapping[str, Any]],
):
    profiled = {
        entry["context"]["resource_id"]: entry["context"]["format"]
        for entry in enrichment
    }
    return sorted(
        {
            label
            for resource in resources
            if (
                label := formats.display_format(
                    formats.format_evidence(
                        resource, profiled.get(resource["id"])
                    )
                )
            )
        },
        key=lambda label: (label.casefold(), label),
    )


_PLACEHOLDER_TAGS = frozenset(
    {"data", "dataset", "n/a", "none", "null", "unknown", "資料", "未分類"}
)
_SHORT_NUMERIC_TAG = re.compile(r"[0-9]{1,3}")


def search_tags(tags: Iterable[str]):
    """Keep searchable tags without changing publisher metadata."""
    return [
        tag
        for tag in tags
        if tag.casefold() not in _PLACEHOLDER_TAGS
        and not _SHORT_NUMERIC_TAG.fullmatch(tag)
    ]


def fess_document(
    corpus: Mapping[str, Any],
    counters: MutableMapping[str, Any],
    *,
    resource_context: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    organization = corpus["organization"]
    temporal = corpus["temporal"]
    bbox = corpus["bbox"]
    resources = corpus["resources"]
    important_parts: list[str] = [
        corpus["name"],
        corpus["title"],
        organization["title"],
        organization["name"],
        corpus["license_title"],
        " ".join(search_tags(corpus["tags"])),
        " ".join(corpus["keywords"]),
        " ".join(corpus["language"]),
        " ".join(corpus["data_type"]),
        " ".join(corpus["resource_formats"]),
        "temporal %s %s %s"
        % (temporal["status"], temporal["start"] or "", temporal["end"] or ""),
        "bbox %s %s %s %s %s"
        % (
            bbox["status"],
            "" if bbox["x_min"] is None else bbox["x_min"],
            "" if bbox["y_min"] is None else bbox["y_min"],
            "" if bbox["x_max"] is None else bbox["x_max"],
            "" if bbox["y_max"] is None else bbox["y_max"],
        ),
    ]

    def important_text():
        yield from important_parts
        yield from (item["name"] for item in resources)
        yield from (item["format"] for item in resources)

    # Fess's ChunkVectorHelper embeds `content`, not `important_content`.
    # Repeat the bounded discovery metadata here so every public dataset has a
    # non-empty semantic representation even when its narrative description is
    # blank.  The lexical importance field remains separate for BM25 ranking.
    # Reserve the leading budget for resource text. Keep the parts lazy so
    # the field budget applies before materializing their concatenation.
    def content_text():
        if resource_context:
            yield corpus["title"]
            for entry in resource_context:
                yield entry["context"]["name"]
                yield entry["context"]["format"]
                yield entry["index_text"]
        yield from important_text()
        yield corpus["notes"]
        yield corpus["remarks"]
        yield corpus["process_step"]
        yield from (item["description"] for item in resources)

    region_text = inferred_region_text(corpus.get("inferred_regions", []))
    title = _redacted_fess_text(
        corpus["title"] or corpus["name"] or corpus["dataset_id"],
        "title",
        counters,
    )
    important = _bounded_join(
        chain((region_text,), important_text()),
        "fess_important_content",
        counters,
        "fess_important_content_truncated",
    )
    content = _bounded_join(
        chain((region_text,), content_text()),
        "fess_content",
        counters,
        "fess_content_truncated",
    )

    def safe_list(values: Iterable[str]) -> list[str]:
        redacted = [
            _redacted_fess_text(value, "list_item", counters)
            for value in values
        ]
        return _unique_names(
            redacted,
            counters,
            "fess_duplicate_list_items_removed_after_redaction",
        )

    document = {
        "url": corpus["url"],
        "title": title,
        "important_content": important,
        "content": content,
        "mimetype": "text/plain",
        "filetype": "txt",
        "label": [CATALOG_LABEL],
        "lang": ["auto"],
        "role": [CATALOG_SEARCH_ROLE],
        "boost": 1.0,
        "virtual_host": [CATALOG_VIRTUAL_HOST],
        "dataset_id": corpus["dataset_id"],
        "name": corpus["name"],
        "notes": _redacted_fess_text(corpus["notes"], "notes", counters),
        "organization_id": _redacted_fess_text(
            organization["id"], "organization", counters
        ),
        "organization_name": _redacted_fess_text(
            organization["name"], "organization", counters
        ),
        "organization_title": _redacted_fess_text(
            organization["title"], "organization", counters
        ),
        "tags": safe_list(corpus["tags"]),
        "groups": safe_list(corpus["groups"]),
        "resource_formats": safe_list(
            _display_formats(resources, resource_context)
        ),
        "license_id": _redacted_fess_text(
            corpus["license_id"], "license", counters
        ),
        "license_title": _redacted_fess_text(
            corpus["license_title"], "license", counters
        ),
        "metadata_created": _redacted_fess_text(
            corpus["metadata_created"], "date", counters
        ),
        "metadata_modified": _redacted_fess_text(
            corpus["metadata_modified"], "date", counters
        ),
        "resource_count": corpus["resource_count"],
        "resource_context": [
            dict(entry["context"]) for entry in resource_context
        ],
    }
    if frozenset(document) != layout.FESS_FIELD_ALLOWLIST:
        raise AssertionError("Fess document escaped its field allowlist")
    if any(
        "@" in item
        for value in document.values()
        for item in (value if isinstance(value, list) else (value,))
        if isinstance(item, str)
    ):
        raise AssertionError("Fess document contains an email-like token")
    return document
