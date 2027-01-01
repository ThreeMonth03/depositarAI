"""Build the optional presentation of a result card."""

import hashlib
import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any

from depositarai.catalog.formats import file_urls
from depositarai.catalog.resources import edition_labels
from depositarai.catalog.search_terms import catalog_comparison_key
from depositarai.serialization import canonical_json

from .card_fields import (
    DISPLAY_STRING_LIMITS,
    MAX_CARD_PRESENTATION_BYTES,
    MAX_MISSING_NAME_CHARS,
    MAX_MISSING_NAMES_CHARS,
    MAX_SUMMARY_CHARS,
    card_presentation_bytes,
)
from .card_text import _display_text, _ellipsize, fallback, process_text
from .file_years import CardTime, _filename_years, _filenames

_HAN_EDITION_DIGIT = "一二三四五六七八九十"
_EDITION_DIGITS = rf"[0-9{_HAN_EDITION_DIGIT}]++"
_EDITION_NUMBER = rf"{_EDITION_DIGITS}(?:\.\d++)*+"
# Skip whole unlabelled numbers so the search never retries their suffixes.
# Leave a decimal part next to Han digits to start a new candidate.
_EDITION = re.compile(
    r"(?P<label>"
    r"(?<![a-z0-9])(?:v(?:er(?:sion)?)?|rev(?:ision)?|ed(?:ition)?|release)"
    r"[-_. ]*+\d+(?:\.\d+)*[a-z]?(?![a-z0-9])|"
    rf"(?:第\s*+)?{_EDITION_NUMBER}(?:版|輯|期)|"
    r"(?:版本|版次)\s*+(?:[:：]\s*+)?\d++(?:\.\d++)*+"
    rf")|{_EDITION_DIGITS}(?:\.\d++(?![{_HAN_EDITION_DIGIT}]))*+"
)


def _editions(
    document: Mapping[str, Any],
    metadata: Mapping[str, Any],
    resources: Sequence[Mapping[str, Any]],
    names: Sequence[str],
):
    title = unicodedata.normalize("NFKC", document["title"])
    markers = (
        match["label"]
        for text in (title, *names)
        for match in _EDITION.finditer(text.casefold())
        if match["label"] is not None
    )
    return edition_labels(
        (
            *metadata.get("edition", ()),
            *(item for row in resources for item in row.get("edition", ())),
            *markers,
        )
    )


def _duplicate_key(
    document: Mapping[str, Any],
    metadata: Mapping[str, Any],
    coverage: Mapping[str, Any],
    urls: Sequence[str],
    names: Sequence[str],
    years: Sequence[int],
):
    title = catalog_comparison_key(document["title"])
    publisher = document["organization_id"]
    if not urls or not title or not publisher:
        return None
    editions = _editions(document, metadata, metadata["resources"], names)
    identity = (
        title,
        publisher,
        urls,
        coverage["start"],
        coverage["end"],
        years,
        editions,
    )
    return hashlib.sha256(canonical_json(identity)).hexdigest()


def card_presentation(
    document: Mapping[str, Any],
    metadata: Mapping[str, Any],
    coverage: Mapping[str, Any],
    *,
    topic: str = "",
    wanted_formats: set[str] | None = None,
    evidence: Sequence[Mapping[str, Any]] = (),
    time: CardTime | None = None,
):
    """Project display evidence without changing published or ranked fields."""
    time = time or CardTime(None, ())
    resources = metadata["resources"]
    resource_urls = [file_urls(resource) for resource in resources]
    urls = sorted({url for links in resource_urls for url in links})
    names = _filenames(resources, urls)
    years = _filename_years(
        names, document["metadata_modified"], time.label_years
    )
    missing = [
        resource
        for resource, links in zip(resources, resource_urls, strict=True)
        if not links
    ]
    # Keep one list entry per resource. An unnamed one is empty. Bound the
    # list's text budget independently of a dataset's resource count.
    name_limit = min(
        MAX_MISSING_NAME_CHARS, MAX_MISSING_NAMES_CHARS // max(1, len(missing))
    )
    missing_links = [
        _ellipsize(
            _display_text(row["name"], DISPLAY_STRING_LIMITS["resource_name"]),
            name_limit,
        )
        for row in missing
    ]
    process = process_text(document, metadata)
    derived: dict[str, Any] = fallback(
        document,
        metadata,
        process,
        topic=topic,
        wanted_formats=wanted_formats or set(),
        evidence=evidence,
        interval=time.interval,
    )
    summary = derived.get("summary")
    if process:
        process = _ellipsize(process, MAX_SUMMARY_CHARS)
        shown = summary["text"] if summary else document["notes"]
        if catalog_comparison_key(process) == catalog_comparison_key(shown):
            process = ""
    fields = {
        **derived,
        "process_step": process,
        "filename_years": (
            years
            if coverage["status"] == "absent"
            else list(time.outside_coverage)
        ),
        "missing_links": missing_links,
        "duplicate_key": _duplicate_key(
            document, metadata, coverage, urls, names, years
        ),
    }
    fields = {key: item for key, item in fields.items() if item}
    if files := fields.get("file_descriptions"):
        while (
            files
            and card_presentation_bytes(fields) > MAX_CARD_PRESENTATION_BYTES
        ):
            files.pop()
        if not files:
            del fields["file_descriptions"]
    return fields
