"""Select the summary's datasets and project their catalog records."""

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, NamedTuple

from depositarai import site
from depositarai.api.conversation.places import matching, names
from depositarai.api.conversation.wire.public_replies import SourceField
from depositarai.api.retrieval.metadata import card_coverage
from depositarai.api.retrieval.results import card_snippet, coverage_counties
from depositarai.api.shared.catalog import withdrawals
from depositarai.api.shared.config import Settings
from depositarai.catalog import regions, spatial
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.formats import canonical_format
from depositarai.eligibility import EligibilityError

from .publisher_text import (
    clean_publisher_label,
    clean_publisher_text,
    without_contacts,
)

MAX_TITLE_CHARS = 500


class Source(NamedTuple):
    field: SourceField | None
    resource_id: str | None = None


class Evidence(NamedTuple):
    field: SourceField | None
    text: str
    resource_id: str | None = None

    @property
    def source(self):
        return Source(self.field, self.resource_id)


class Preview(dict[str, Any]):
    """Keep the card's ID outside the dictionary sent to the model."""

    def __init__(self, resource: Mapping[str, Any]):
        super().__init__(
            name=clean_publisher_label(resource["name"], 120),
            format=resource["format"],
            columns=[
                clean_publisher_label(column)
                for column in resource["columns"][:16]
            ],
            excerpt=clean_publisher_text(resource["excerpt"], 200),
        )
        self.resource_id: str | None = resource.get("resource_id") or None


class SummaryRecord(dict[str, Any]):
    """The model sees the dictionary. The check can read the full record."""

    def __init__(
        self, document: Mapping[str, Any], conditions: Mapping[str, Any]
    ):
        super().__init__()
        self.counties = coverage_counties(conditions) or []
        self.snippet = str(card_snippet(document["notes"])["snippet"])
        self.place_fields = (
            Evidence("title", document["title"]),
            Evidence("description", document["notes"]),
            Evidence("publisher", document["organization_title"]),
            *(Evidence(None, tag) for tag in document["tags"]),
            *(
                Evidence("filename", item["name"], item.get("resource_id"))
                for item in document["resource_context"]
            ),
            *(
                Evidence(None, name)
                for name, _ in conditions.get("resource_names", ())
            ),
        )


def require_eligible(dataset_ids: Sequence[str], settings: Settings):
    if not withdrawals(settings).ids.isdisjoint(dataset_ids):
        raise EligibilityError("overview dataset is withdrawn")


def select_datasets(
    dataset_ids: Sequence[str], bundle: CatalogBundle, settings: Settings
):
    """Return the model's view of each requested dataset, in card order."""
    documents = bundle.by_id
    if not set(dataset_ids) <= documents.keys():
        raise ValueError("overview dataset is not in the sealed catalog")
    require_eligible(dataset_ids, settings)
    return [
        dataset_input(
            number,
            documents[dataset_id],
            bundle.condition_metadata[dataset_id],
        )
        for number, dataset_id in enumerate(dataset_ids, 1)
    ]


def dataset_input(
    number: int, document: Mapping[str, Any], conditions: Mapping[str, Any]
) -> dict[str, Any]:
    """Project one sealed catalog document and its condition metadata into
    bounded model input."""
    temporal = conditions["temporal"]
    if conditions.get("title_coverage"):
        temporal = card_coverage(conditions)
    record = SummaryRecord(document, conditions)
    record.update(
        {
            "number": number,
            "title": without_contacts(document["title"][:MAX_TITLE_CHARS]),
            "organization": clean_publisher_label(
                document["organization_title"]
            ),
            "description": clean_publisher_text(document["notes"], 600),
            "coverage": {
                "start": temporal["start"],
                "end": temporal["end"],
                "source": temporal.get("source", "metadata"),
            },
            "file_years": sorted(conditions["file_years"]),
            "formats": _formats(document["resource_formats"]),
            "tags": [
                clean_publisher_label(tag) for tag in document["tags"][:12]
            ],
            "resources": [
                Preview(resource)
                for resource in document["resource_context"][:3]
            ],
        }
    )
    return record


def _formats(labels: Sequence[str]):
    """Return all known formats and the first of the other labels."""
    known = dict.fromkeys(filter(None, map(canonical_format, labels)))
    others = [label for label in labels if not canonical_format(label)]
    return [*known, *map(clean_publisher_label, others[:12])]


# A denial of a name is about the wording of the record, not its location.
_DENIAL = re.compile(
    r"(?:\bdoes(?:n['’]t| not) (?:name|mention)|未提及|沒有提到)\s*$",
    re.I,
)


class _Place(NamedTuple):
    start: int
    end: int
    name: str
    kind: str
    codes: tuple[str, ...]


def _places(text: str, *, record: bool = False) -> Iterable[_Place]:
    """Prefer the whole name, including its county, to a name inside it."""
    text = matching.with_traditional_names(text.replace("台", "臺"))
    spans = [
        *matching.administrative_spans(text, record=record),
        *regions.place_spans(text),
    ]
    last = 0
    for start, end, kind, codes in sorted(
        spans, key=lambda hit: (hit[0], -hit[1])
    ):
        if start < last:
            continue
        last = end
        place = _Place(start, end, text[start:end].casefold(), kind, codes)
        if _is_location(text, place, record=record):
            yield place


def _is_location(text: str, place: _Place, *, record: bool) -> bool:
    if place.kind == "town":
        return not regions.generic_town(place.name)
    if place.kind == "county":
        return record or not names.has_name_suffix(text, place.end)
    # A park name can itself end in a gazetteer entry, as in 大安森林公園.
    return not (
        place.kind == "place"
        and place.start
        and text[place.start - 1].isalpha()
        and not regions.location_prefix(text[place.start - 1])
        and names._FEATURE_SUFFIX.search(text, place.start, place.end)
    )


def _place_fields(record: Mapping[str, Any]) -> Iterable[Evidence]:
    if isinstance(record, SummaryRecord):
        yield from record.place_fields
    else:
        yield Evidence("title", record.get("title", ""))
        yield Evidence("description", record.get("description", ""))
        yield Evidence("publisher", record.get("organization", ""))
        for tag in record.get("tags", ()):
            yield Evidence(None, tag)
    for resource in record.get("resources", ()):
        key = resource.resource_id if isinstance(resource, Preview) else None
        if not isinstance(record, SummaryRecord):
            yield Evidence("filename", resource.get("name", ""))
        for column in resource.get("columns", ()):
            yield Evidence("column", column, key)
        yield Evidence("excerpt", resource.get("excerpt", ""), key)


def _covers(claim: _Place, source: _Place) -> bool:
    if claim.name == source.name:
        return True
    if source.kind == "region":
        return claim.kind == "region" and source.codes == claim.codes
    if source.kind == "linear":
        return False
    if claim.kind == "region":
        return all(
            code[:5] in spatial.regions()[claim.codes[0]]
            for code in source.codes
        )
    if claim.kind == "town":
        return set(source.codes) <= set(claim.codes)
    return claim.kind == "county" and all(
        code[:5] in claim.codes for code in source.codes
    )


class FieldHit(NamedTuple):
    start: int
    end: int
    sources: set[Source]


def _record_places(record: Mapping[str, Any]):
    for evidence in _place_fields(record):
        normalized = unicodedata.normalize("NFKC", evidence.text)
        visible = normalized
        if evidence.field == "description" and isinstance(
            record, SummaryRecord
        ):
            visible = unicodedata.normalize("NFKC", record.snippet)
        for place in _places(normalized, record=True):
            # The full notes can support a place beyond the card's excerpt.
            shown = normalized[place.start : place.end] in visible
            yield place, evidence.source if shown else Source(None)


def checked_places(text: str, record: Mapping[str, Any]):
    """Return the supported name spans, or None for an unsupported place."""
    if site.SITE.address != site.BUILT_IN.address:
        return []
    claims = [
        place
        for place in _places(text)
        if not _DENIAL.search(text, 0, place.start)
    ]
    if not claims:
        return []
    evidence = list(_record_places(record))
    supported: list[FieldHit] = []
    counties = record.counties if isinstance(record, SummaryRecord) else ()
    for claim in claims:
        if claim.kind == "county" and set(claim.codes).intersection(counties):
            sources = {Source("place")}
        else:
            sources = {
                source for place, source in evidence if _covers(claim, place)
            }
        if not sources:
            return None
        supported.append(FieldHit(claim.start, claim.end, sources))
    return supported
