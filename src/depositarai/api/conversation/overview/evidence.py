"""Select the summary's datasets and project their catalog records."""

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from math import fsum
from typing import Any, NamedTuple

from depositarai import site
from depositarai.api.conversation.places import matching, names
from depositarai.api.conversation.wire.public_replies import SourceField
from depositarai.api.retrieval.card_fields import card_coverage
from depositarai.api.retrieval.card_text import publisher_remarks
from depositarai.api.retrieval.results import (
    card_snippet,
    coverage_counties,
    place_relation,
)
from depositarai.api.shared.catalog import withdrawals
from depositarai.api.shared.config import Settings
from depositarai.catalog import regions, resources, spatial
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.formats import canonical_format, format_labels
from depositarai.catalog.public_values import between_contacts
from depositarai.catalog.search_terms import (
    catalog_comparison_key,
    column_search_terms,
    literal_text,
    search_terms,
)
from depositarai.catalog.shortening import cut_text
from depositarai.eligibility import EligibilityError

from .publisher_text import (
    clean_description,
    clean_publisher_label,
    clean_publisher_text,
    without_contacts,
)

MAX_TITLE_CHARS = 500
MAX_FILE_NAME_CHARS = 120
MAX_FILE_DESCRIPTION_CHARS = 128


class Source(NamedTuple):
    field: SourceField | None
    resource_id: str | None = None


class Evidence(NamedTuple):
    field: SourceField | None
    text: str
    resource_id: str | None = None
    is_description: bool = False

    @property
    def source(self):
        return Source(self.field, self.resource_id)


def _without_at_signs(text: str):
    return " ".join(token for token in text.split() if "@" not in token)


class Preview(dict[str, Any]):
    """Keep the card's ID outside the dictionary sent to the model.

    The model gets 16 column names. The others still say what the file has.
    """

    def __init__(self, resource: Mapping[str, Any]):
        columns = [
            clean_publisher_label(column) for column in resource["columns"]
        ]
        # The card has the same gaps, and they leave the rest its room.
        excerpt = "...".join(
            between_contacts(clean_publisher_text(resource["excerpt"]))
        )
        super().__init__(
            name=clean_publisher_label(resource["name"], MAX_FILE_NAME_CHARS),
            format=resource["format"],
            columns=columns[:16],
            excerpt=cut_text(excerpt, 200),
        )
        self.more_columns = columns[16:]
        self.resource_id: str | None = resource.get("resource_id") or None

    @property
    def all_columns(self) -> list[str]:
        return [*self["columns"], *self.more_columns]

    def for_writer(self, request: str):
        """Show the columns that the visitor asks about before any others."""
        if not self.more_columns:
            return self
        limit = len(self["columns"])
        names = self.all_columns
        labels = list(map(literal_text, names))
        asked = search_terms(request)
        matches = [column_search_terms(name) & asked for name in names]
        common = Counter(word for words in matches for word in words)
        scores = [fsum(1 / common[w] for w in words) for words in matches]
        order = sorted(range(len(names)), key=scores.__getitem__, reverse=True)

        # Keep a value beside a matching extension such as its unit or flag.
        chosen: set[int] = set()
        for i in order:
            group = {i}
            for j in (i - 1, i + 1):
                if (
                    0 <= j < len(names)
                    and matches[i] & matches[j]
                    and labels[max(i, j)].startswith(labels[min(i, j)])
                ):
                    group.add(j)
            if len(chosen | group) <= limit:
                chosen.update(group)
        remaining = [i for i in order if i not in chosen]
        chosen.update(remaining[: limit - len(chosen)])
        return {**self, "columns": [names[i] for i in sorted(chosen)]}


def _files(document: Mapping[str, Any], conditions: Mapping[str, Any]):
    visible = [
        Preview(item)
        for item in document["resource_context"][: resources.MAX_RESOURCES]
    ]
    previews = {item.resource_id: item for item in visible if item.resource_id}
    files: list[dict[str, Any]] = list(visible)
    title = catalog_comparison_key(
        cut_text(document["title"], MAX_FILE_DESCRIPTION_CHARS)
    )
    seen: set[str] = set()
    for key, name, description in conditions.get("resource_descriptions", ()):
        text = _without_at_signs(clean_description(description))
        text = cut_text(text, MAX_FILE_DESCRIPTION_CHARS)
        comparison = catalog_comparison_key(text)
        if not comparison or comparison == title or comparison in seen:
            continue
        label = _without_at_signs(clean_publisher_label(name, None))
        if comparison == catalog_comparison_key(
            cut_text(label, MAX_FILE_DESCRIPTION_CHARS)
        ):
            continue
        seen.add(comparison)
        if preview := previews.get(key):
            preview["description"] = text
        else:
            files.append(
                {
                    "name": cut_text(label, MAX_FILE_NAME_CHARS),
                    "description": text,
                }
            )
        if len(seen) == resources.MAX_RESOURCES:
            break
    return files


def description_evidence(record: Mapping[str, Any], text: str):
    """A file description can point only to the name of its own preview."""
    if isinstance(record, Preview) and record.resource_id:
        return Evidence("filename", text, record.resource_id, True)
    if "name" in record or (
        isinstance(record, SummaryRecord) and record.uses_remarks
    ):
        return Evidence(None, text, is_description=True)
    return Evidence("description", text, is_description=True)


class SummaryRecord(dict[str, Any]):
    """The model sees the dictionary. The check can read the full record."""

    def __init__(
        self,
        document: Mapping[str, Any],
        conditions: Mapping[str, Any],
        place: str | None,
    ):
        super().__init__()
        self.counties = coverage_counties(conditions) or []
        self.relation = place_relation(conditions, place)
        if self.counties or place:
            self["area"] = _area(
                conditions, self.counties, place, self.relation
            )
        remarks = publisher_remarks(document, conditions)
        self.uses_remarks = bool(remarks)
        self.description = clean_description(remarks or document["notes"], 600)
        self.snippet = remarks or str(
            card_snippet(document["notes"], document["title"])["snippet"]
        )
        self.place_fields = (
            Evidence("title", document["title"]),
            Evidence(None, self.description)
            if remarks
            else Evidence("description", document["notes"]),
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


def _area(
    conditions: Mapping[str, Any],
    counties: Sequence[str],
    place: str | None,
    relation: str | None,
):
    """Give the writer the card's area and only towns named in the text."""
    area: dict[str, Any] = {
        "counties": [spatial.area_name(code) for code in counties]
    }
    extent = conditions.get("extent", spatial.UNKNOWN)
    if extent["provenance"] == "inferred_region":
        area["towns"] = [spatial.area_name(code) for code in extent["codes"]]
    if place:
        area["requested"] = spatial.area_name(place.partition(":")[2])
        if relation:
            area["relation"] = relation
    return area


def require_eligible(dataset_ids: Sequence[str], settings: Settings):
    if not withdrawals(settings).ids.isdisjoint(dataset_ids):
        raise EligibilityError("overview dataset is withdrawn")


def select_datasets(
    dataset_ids: Sequence[str],
    bundle: CatalogBundle,
    settings: Settings,
    place: str | None = None,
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
            place,
        )
        for number, dataset_id in enumerate(dataset_ids, 1)
    ]


def dataset_input(
    number: int,
    document: Mapping[str, Any],
    conditions: Mapping[str, Any],
    place: str | None = None,
) -> dict[str, Any]:
    """Project one sealed catalog document and its condition metadata into
    bounded model input."""
    temporal = conditions["temporal"]
    if conditions.get("title_coverage"):
        temporal = card_coverage(conditions)
    record = SummaryRecord(document, conditions, place)
    record.update(
        {
            "number": number,
            "title": cut_text(
                without_contacts(document["title"]), MAX_TITLE_CHARS
            ),
            "organization": clean_publisher_label(
                document["organization_title"]
            ),
            "description": record.description,
            "coverage": {
                "start": temporal["start"],
                "end": temporal["end"],
                "source": temporal.get("source", "metadata"),
            },
            "file_years": sorted(conditions["file_years"]),
            "formats": _formats(format_labels(document, conditions)),
            "tags": [
                clean_publisher_label(tag) for tag in document["tags"][:12]
            ],
            "resources": _files(document, conditions),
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
    parent = ()
    for start, end, kind, codes in sorted(
        spans, key=lambda hit: (hit[0], -hit[1])
    ):
        if start < last:
            continue
        if (
            kind == "town"
            and parent
            and re.fullmatch(r"\s*的?\s*", text[last:start])
        ):
            codes = tuple(code for code in codes if code[:5] in parent)
        parent = codes if kind == "county" else ()
        last = end
        place = _Place(start, end, text[start:end].casefold(), kind, codes)
        if kind == "town" and (feature := _feature(text, place)):
            last = feature.end
            yield feature
        elif _is_location(text, place, record=record):
            yield place


def _feature(text: str, place: _Place):
    """The river named for a town can support its name, not the town."""
    if suffix := names.feature_suffix(text, (place.start, place.end)):
        end = suffix.end()
        # A river's name shares a stem with a town. Its code identifies
        # the stem only, and never supplies evidence for the town itself.
        name = text[place.start : end].casefold()
        if suffix[0].strip().casefold() in {"河", "river"}:
            name = "river"
        return _Place(place.start, end, name, "feature", place.codes)
    return None


def _is_location(text: str, place: _Place, *, record: bool) -> bool:
    if place.kind == "town":
        # A river or station named for a town does not locate the data there.
        return not (
            regions.generic_town(place.name)
            or names.names_feature(text, (place.start, place.end))
        )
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


def _file_fields(
    resource: Mapping[str, Any], *, summary: bool
) -> Iterable[Evidence]:
    key = resource.resource_id if isinstance(resource, Preview) else None
    if not summary:
        yield Evidence("filename", resource.get("name", ""), key)
    elif not isinstance(resource, Preview):
        yield Evidence(None, resource.get("name", ""))
    if description := resource.get("description"):
        yield description_evidence(resource, description)
    columns = (
        resource.all_columns
        if isinstance(resource, Preview)
        else resource.get("columns", ())
    )
    for column in columns:
        yield Evidence("column", column, key)
    yield Evidence("excerpt", resource.get("excerpt", ""), key)


def _place_fields(record: Mapping[str, Any]) -> Iterable[Evidence]:
    if isinstance(record, SummaryRecord):
        yield from record.place_fields
    else:
        yield Evidence("title", record.get("title", ""))
        yield Evidence("description", record.get("description", ""))
        yield Evidence("publisher", record.get("organization", ""))
        for tag in record.get("tags", ()):
            yield Evidence(None, tag)
    summary = isinstance(record, SummaryRecord)
    for resource in record.get("resources", ()):
        yield from _file_fields(resource, summary=summary)


def _covers(claim: _Place, source: _Place) -> bool:
    if claim.kind == "feature" or source.kind == "feature":
        return (
            claim.kind == source.kind
            and claim.name == source.name
            and bool(claim.codes)
            and set(claim.codes) == set(source.codes)
        )
    if claim.name == source.name and claim.codes == source.codes:
        return bool(source.codes)
    if not source.codes or not claim.codes:
        return False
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
            source = evidence.source if shown else Source(None)
            yield place._replace(start=0, end=0), source


def _scoped_evidence(record: Mapping[str, Any], counties: Sequence[str]):
    """Use a single record county to resolve an otherwise ambiguous town."""
    # A record can repeat a name thousands of times, which says no more.
    evidence = [*dict.fromkeys(_record_places(record))]
    parents = set(counties)
    for place, _ in evidence:
        if place.kind == "county":
            parents.update(place.codes)
    if len(parents) != 1:
        return evidence
    for i, (place, source) in enumerate(evidence):
        if place.kind == "town" and len(place.codes) > 1:
            codes = tuple(code for code in place.codes if code[:5] in parents)
            if codes:
                evidence[i] = place._replace(codes=codes), source
    return evidence


def _place_sources(
    claim: _Place,
    text: str,
    record: Mapping[str, Any],
    evidence: Sequence[tuple[_Place, Source]],
):
    publisher = record.get("organization", "")
    # Only the full publisher name can support a town by itself.
    location = claim.kind == "town" and not any(
        m.start() <= claim.start and claim.end <= m.end()
        for m in re.finditer(re.escape(publisher), text, re.I)
    )
    sources = {
        source
        for place, source in evidence
        if _covers(claim, place)
        and not (location and source.field == "publisher")
    }
    if sources or not location or not isinstance(record, SummaryRecord):
        return sources
    # The writer sees inferred towns, but the card only shows counties.
    # The requested town alone is no evidence.
    for name in record.get("area", {}).get("towns", ()):
        if any(_covers(claim, p) for p in _places(name)):
            return {Source(None)}
    return sources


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
    counties = record.counties if isinstance(record, SummaryRecord) else ()
    evidence = _scoped_evidence(record, counties)
    supported: list[FieldHit] = []
    for claim in claims:
        if claim.kind == "county" and set(claim.codes).intersection(counties):
            sources = {Source("place")}
        else:
            sources = _place_sources(claim, text, record, evidence)
        if not sources:
            return None
        supported.append(FieldHit(claim.start, claim.end, sources))
    return supported
