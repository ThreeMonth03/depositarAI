"""Read eligible catalog records and their files in the required order."""

import asyncio
import contextlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from depositarai.api.retrieval.card_fields import (
    licence_line,
)
from depositarai.api.retrieval.card_text import fallback
from depositarai.api.retrieval.file_years import file_matches_period
from depositarai.api.retrieval.schemas import (
    Card,
    ResourceLink,
)
from depositarai.api.shared.catalog import (
    catalog_display_metadata,
    filename,
    filename_text,
    lookups,
    sealed_bundle,
    withdrawals,
)
from depositarai.api.shared.catalog_limits import MAX_MATCHED_RESOURCES
from depositarai.api.shared.config import Settings
from depositarai.api.shared.dates import Interval
from depositarai.catalog.choices import CHOICES, Text
from depositarai.catalog.coverage import dated_versions
from depositarai.catalog.errors import BundleError
from depositarai.catalog.formats import file_urls
from depositarai.catalog.resources import MAX_RESOURCE_NAME_CHARS, resource_url
from depositarai.catalog.search_terms import (
    search_terms,
)
from depositarai.conditions.predicates import resource_formats
from depositarai.eligibility import EligibilityError

from . import cues
from .file_versions import filename_version
from .format_wording import stated_formats
from .turn.condition_names import names_choice
from .wire.types import ShownRecord, TurnRequest

MAX_EVIDENCE = 12


UNNAMED = "目錄未標示名稱"


@dataclass(frozen=True)
class Resource:
    name: str
    format: str
    link: ResourceLink | None
    has_file_url: bool
    description: str
    created: str
    modified: str
    size: int | float | None
    version_date: str | None
    version_tag: str | None
    family: str

    def fields(self):
        return {
            "name": self.name,
            "format": self.format,
            "description": self.description,
            "created": self.created,
            "modified": self.modified,
            "size": self.size,
            "version_date": self.version_date,
            "version_tag": self.version_tag,
        }


Evidence = tuple[
    Mapping[str, Any],
    Mapping[str, Any],
    Text | None,
    list[Resource],
    tuple[Resource, ...],
]


def shown_records(settings: Settings, request: TurnRequest):
    """Use eligibility and snapshot titles while keeping displayed ranks."""
    if not request.previous_dataset_ids:
        return []
    try:
        bundle = sealed_bundle(settings)
        excluded = withdrawals(settings).ids
    except (BundleError, EligibilityError, OSError):
        return []
    return [
        ShownRecord(
            rank=rank,
            dataset_id=key,
            title=row["title"][:250],
            file_count=bundle.by_id.get(key, {}).get("resource_count"),
        )
        for rank, key in enumerate(request.previous_dataset_ids, 1)
        if key not in excluded and (row := bundle.condition_metadata.get(key))
    ]


async def condition_metadata(settings: Settings, identifiers: Iterable[str]):
    """Read the current catalog rows of datasets that are still eligible."""
    try:
        bundle = await asyncio.to_thread(sealed_bundle, settings)
        withdrawn = withdrawals(settings).ids
    except (BundleError, EligibilityError, OSError):
        return {}
    return {
        key: row
        for key in identifiers
        if key not in withdrawn and (row := bundle.condition_metadata.get(key))
    }


def _compact(value: object, limit: int):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _resource(
    dataset_url: str, entry: Mapping[str, Any], legacy: Mapping[str, str]
):
    name = _compact(entry["name"], MAX_RESOURCE_NAME_CHARS) or UNNAMED
    fmt = _compact(entry["format"], 40)
    has_file_url = bool(file_urls(entry))
    link = None
    if has_file_url and isinstance(entry["id"], str):
        with contextlib.suppress(ValueError):
            link = ResourceLink(
                name=name,
                format=fmt,
                url=resource_url(dataset_url, entry["id"].lower()),
            )
    version, tag, family = filename_version(
        entry["name"] or "", legacy.get(link.url) if link else None
    )
    return Resource(
        name,
        fmt,
        link,
        has_file_url,
        _compact(entry["description"], 360),
        _compact(entry["created"], 48),
        _compact(entry["last_modified"], 48),
        entry["size"],
        version,
        tag,
        family,
    )


def _catalog_rows(settings: Settings, identifiers: Iterable[str]):
    bundle = sealed_bundle(settings)
    eligible = set(identifiers) - withdrawals(settings).ids
    if not eligible:
        return
    metadata = catalog_display_metadata(
        settings.bundle_path, settings.manifest_sha256
    )
    # A single record needs no ordering. Keep catalog order for a group.
    if len(eligible) == 1:
        identifier = eligible.pop()
        if identifier in bundle.by_id:
            yield (
                bundle.by_id[identifier],
                metadata[identifier],
                bundle.condition_metadata[identifier],
            )
        return
    for document in bundle.documents:
        identifier = document["dataset_id"]
        if identifier in eligible:
            yield (
                document,
                metadata[identifier],
                bundle.condition_metadata[identifier],
            )


def _project(
    document: Mapping[str, Any], entries: Sequence[Mapping[str, Any]]
):
    url = document["url"]
    legacy = {
        link: day.isoformat()
        for day, _, _, link in dated_versions(
            url,
            (
                entry
                for entry in entries
                if all(
                    isinstance(entry.get(k), str)
                    for k in ("id", "name", "format")
                )
            ),
        )
    }
    return tuple(_resource(url, row, legacy) for row in entries)


def asks_licence(question: str):
    """Whether the catalog answers, and no text in a file does.

    A question about the inside of a file is about the file.
    """
    return names_choice(question, "licence") and not cues.asks_inside_a_file(
        question
    )


def evidence(
    settings: Settings,
    identifier: str,
    question: str,
    period: Interval | None = None,
):
    """Return evidence for one eligible dataset, or None if unavailable.

    The tuple holds the document, summary, requested licence if any,
    the best files for the question and all files in catalog order.
    """
    for document, metadata, conditions in _catalog_rows(
        settings, (identifier,)
    ):
        rows = _project(document, metadata["resources"])
        interval = period.compile() if period else None
        ordered = _rank_resources(
            document, metadata, rows, search_terms(question), interval
        )
        return (
            document,
            fallback(
                document,
                metadata,
                topic=question,
                wanted_formats=stated_formats(question),
                evidence=conditions.get("resource_evidence", ()),
                interval=interval,
            ),
            _licence(settings, document) if asks_licence(question) else None,
            ordered[:MAX_EVIDENCE],
            rows,
        )
    return None


def _licence(settings: Settings, document: Mapping[str, Any]):
    rows = sealed_bundle(settings).condition_metadata
    return licence_line(document, rows[document["dataset_id"]])


def still_eligible(settings: Settings, identifier: str):
    return identifier not in withdrawals(settings).ids


def _relevance(row: Resource, terms: set[str]):
    return (
        3 * len(terms & search_terms(row.name))
        + len(terms & search_terms(row.description))
        + 3 * len(terms & search_terms(row.format))
        + 2 * len(terms & search_terms(row.version_date or ""))
    )


def file_count_answer(
    settings: Settings, record: ShownRecord, fmt: str, english: bool
):
    """Use the card total and all format evidence, beyond the citations."""
    metadata = sealed_bundle(settings).condition_metadata[record.dataset_id]
    access = next(choice for choice in CHOICES if choice.name == "file_access")
    if note := access.on_card.get(metadata.get("inferred_file_access", "")):
        return note[int(english)]
    total = record.file_count
    text = (
        f"This dataset has {total} {'file' if total == 1 else 'files'}"
        if english
        else f"這筆資料集有 {total} 個檔案"
    )
    if not fmt:
        return text + ("." if english else "。")
    rows = metadata.get("resource_evidence", ())
    formats = stated_formats(fmt)
    matches = [resource_formats(row) for row in rows]
    if len(rows) != total or not all(known for _, known in matches):
        return text + (
            f". We can’t tell how many are {fmt}."
            if english
            else f"，但無法確認其中有幾個是 {fmt}。"
        )
    count = sum(bool(names & formats) for names, _ in matches)
    if english:
        return f"{text}. {fmt} files: {count or 'none'}."
    return text + (
        f"，其中 {count} 個是 {fmt}。" if count else f"，沒有 {fmt}。"
    )


def _rank_resources(
    document: Mapping[str, Any],
    metadata: Mapping[str, Any],
    rows: Sequence[Resource],
    terms: set[str],
    interval: tuple[int, int] | None,
    allowed: set[int] | None = None,
):
    modified = document.get("metadata_modified")
    ranked = [
        (
            _relevance(row, terms),
            file_matches_period(file, modified, interval),
            row,
        )
        for index, (row, file) in enumerate(
            zip(rows, metadata["resources"], strict=True)
        )
        if allowed is None or index in allowed
    ]
    ranked.sort(key=lambda item: item[:2], reverse=True)
    return [row for _, _, row in ranked]


def link_stored_files(settings: Settings, cards: Sequence[Card], query: str):
    """Show the name that led to this card on the verified resource link."""
    owners = lookups(settings).files.get(filename(query), ())
    uploads = {o.dataset_id: o.uploads for o in owners if o.uploads}
    for card in cards:
        links = [
            link
            for file in uploads.get(card.dataset_id, ())
            if (link := _resource(card.url, file, {}).link)
        ]
        if len(links) == 1:
            links[0].name = filename_text(query)
        if links:
            card.matched_resources = links
            names = {
                link.url: link.name for link in links if link.name != UNNAMED
            }
            for preview in card.resource_context:
                if preview.url in names:
                    preview.name = names[preview.url]
    return bool(uploads)


def resource_links(
    settings: Settings,
    cards: Sequence[Card],
    name: str,
    query: str,
    period: Interval | None = None,
):
    """Link the files of each card in one canonical format."""
    interval = period.compile() if period else None
    terms = search_terms(query)
    matches = {}
    for document, metadata, conditions in _catalog_rows(
        settings, (card.dataset_id for card in cards)
    ):
        if not metadata["resources"]:
            continue
        rows = _project(document, metadata["resources"])
        evidence = conditions["resource_evidence"]
        allowed = {
            index
            for index, (row, entry) in enumerate(
                zip(rows, evidence, strict=True)
            )
            if row.link and name in resource_formats(entry)[0]
        }
        resources = _rank_resources(
            document, metadata, rows, terms, interval, allowed
        )
        links = [row.link for row in resources if row.link]
        if links:
            matches[document["dataset_id"]] = links[:MAX_MATCHED_RESOURCES]
    return matches
