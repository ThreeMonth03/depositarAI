"""Fields read by the API from the corpus and the original records."""

import hashlib
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

from depositarai.ckan_ids import CKAN_UUID, DOI_TEXT
from depositarai.serialization import canonical_json
from depositarai.site import SITE

from .formats import alternate_urls, file_url, file_urls
from .metadata import STRING_LIMITS, _clean_unicode, ordered_resources
from .public_values import citation_text
from .resources import edition_labels, is_active
from .search_terms import catalog_comparison_key, subject_terms

_DOI = re.compile(DOI_TEXT, re.I | re.ASCII)
DOI_WRAPPER = r"(?:https?://(?:dx\.)?doi\.org/|doi:)"
_DOI_PREFIX = re.compile("^" + DOI_WRAPPER, re.I)
_ARK = re.compile(r"ark:/?[0-9]+/[a-z0-9._/%~+-]+", re.I | re.ASCII)


@dataclass(frozen=True)
class PublicKey:
    value: str
    kind: str
    dataset_id: str
    # Several verified readings can belong to one DOI in the message.
    source: str | None = None


def public_key(value: str):
    if CKAN_UUID.fullmatch(value.lower()):
        return value.lower()
    if value.startswith(SITE.address + "/dataset/"):
        return value.removeprefix(SITE.address)
    doi = _DOI_PREFIX.sub("", value, count=1)
    return doi.lower() if _DOI.fullmatch(doi) else value


def declared_identifiers(source: Mapping[str, Any]):
    """Read only explicit dataset-level persistent identifiers."""
    ark = source.get("ark")
    if isinstance(ark, str) and len(ark) <= 256 and _ARK.fullmatch(ark):
        yield ark, "ark"
    for field in ("doi", "url"):
        value = source.get(field)
        if isinstance(value, str) and len(value) <= 256:
            doi = _DOI_PREFIX.sub("", value, count=1)
            if _DOI.fullmatch(doi):
                yield doi, "doi"


def _display_string(value: Any, limit: int):
    return value if isinstance(value, str) and len(value) <= limit else None


def _display_editions(raw: Mapping[str, Any]):
    return tuple(
        value
        for field in ("version", "edition")
        if type(value := raw.get(field)) in (str, int)
        and len(str(value)) <= STRING_LIMITS["list_item"]
    )


def _upload_segment(raw: Mapping[str, Any]):
    if raw.get("url_type") != "upload" or not is_active(raw):
        return ""
    url = file_url(raw.get("url"))
    return urlsplit(url).path.rsplit("/", 1)[-1] if url else ""


def _display_resource(resource: Mapping[str, Any], raw: Mapping[str, Any]):
    return MappingProxyType(
        {
            **resource,
            "upload_segment": _upload_segment(raw),
            "file_name": _display_string(
                raw.get("file_name"), STRING_LIMITS["resource_name"]
            ),
            "edition": _display_editions(raw),
            "alternate_urls": alternate_urls(raw),
        }
    )


def _unrelated_to(
    words: frozenset[str], subjects: Mapping[frozenset[str], int]
):
    """Return the earlier unrelated subjects, or None on finding a triple."""
    unrelated = 0
    for index, (seen, earlier) in enumerate(subjects.items()):
        if 2 * len(words & seen) >= min(len(words), len(seen)):
            continue
        if earlier & unrelated:
            return None
        unrelated |= 1 << index
    return unrelated


def _unrelated_titles(titles: Sequence[str]):
    # Count a series of editions as one subject. A shared project name
    # alone need not make two reports about the same thing.
    subjects: dict[frozenset[str], int] = {}
    common: frozenset[str] | None = None
    for title in titles:
        words = frozenset(
            term for term in subject_terms(title) if not term.isdigit()
        )
        if not words or words in subjects:
            continue
        # If half this title occurs in every earlier title, it cannot
        # be unrelated to any of them. Keep it for later comparisons.
        common = words if common is None else words & common
        if 2 * len(common) >= len(words):
            subjects[words] = 0
            continue
        # Each mask names the earlier subjects unrelated to its key.
        # A third subject completes a triple if it meets both ends
        # of any such pair. Adding a title cannot destroy that evidence.
        unrelated = _unrelated_to(words, subjects)
        if unrelated is None:
            return True
        subjects[words] = unrelated
    return False


def _description_groups(records: Sequence[Mapping[str, Any]]):
    groups: dict[tuple[str, str], dict[str, list[int]]] = defaultdict(dict)
    for record in records:
        organization = record["organization"]
        if not isinstance(organization, Mapping):
            continue
        publisher = organization.get("id")
        if not isinstance(publisher, str) or not publisher:
            continue
        identifier = record["dataset_id"]
        for position, file in enumerate(record["resources"]):
            if key := catalog_comparison_key(file["description"]):
                group = groups[publisher, key]
                group.setdefault(identifier, []).append(position)
    return groups.values()


def repeated_descriptions(
    records: Sequence[Mapping[str, Any]], recipe_version: int | None
):
    """Find descriptions shared by three unrelated records of one publisher.

    Return positions in corpus order, counting each dataset only once.
    """
    if (recipe_version or 0) < 6:
        return {}
    titles = {record["dataset_id"]: record["title"] for record in records}
    repeated: dict[str, list[int]] = defaultdict(list)
    for group in _description_groups(records):
        if len(group) >= 3 and _unrelated_titles(
            [titles[key] for key in group]
        ):
            for identifier, positions in group.items():
                repeated[identifier].extend(positions)
    return {key: sorted(positions) for key, positions in repeated.items()}


def _citation(
    row: Mapping[str, Any],
    source: Mapping[str, Any],
    identifiers: Sequence[tuple[str, str]],
):
    fields = {}
    author = row["author"]
    if (
        isinstance(author, str)
        and len(author) <= STRING_LIMITS["person"]
        and (name := citation_text(author))
    ):
        fields["author"] = name
    version = source.get("version")
    if type(version) in (str, int):
        text = citation_text(_clean_unicode(str(version), {}), version=True)
        if text and len(text) <= STRING_LIMITS["list_item"]:
            fields["version"] = text
    dois = [value for value, kind in identifiers if kind == "doi"]
    if len({public_key(doi) for doi in dois}) == 1:
        fields["doi"] = dois[0]
    return MappingProxyType(fields)


def display_row(
    row: Mapping[str, Any],
    source: Mapping[str, Any],
    identifiers: Sequence[tuple[str, str]],
) -> MappingProxyType[str, Any]:
    original = ordered_resources(
        source.get("resources") or (), {}, row["dataset_id"]
    )
    resources = tuple(
        _display_resource(resource, raw)
        for resource, (_, raw) in zip(row["resources"], original, strict=True)
    )
    return MappingProxyType(
        {
            "remarks": row["remarks"],
            "process_step": row["process_step"],
            "repeated_descriptions": tuple(
                row.get("repeated_descriptions", ())
            ),
            "edition": _display_editions(source),
            "citation": _citation(row, source, identifiers),
            "resources": resources,
        }
    )


def _file_evidence(resource: Mapping[str, Any]):
    # The API reads the name and format even when a file has no link.
    return (
        resource["id"],
        resource["name"],
        resource["format"],
        resource["description"],
        resource["created"],
        resource["last_modified"],
        resource["size"],
        resource["file_name"] or "",
        resource["upload_segment"],
        sorted(set(file_urls(resource))),
    )


def presentation_digest(
    row: Mapping[str, Any],
    identifiers: Sequence[tuple[str, str]],
    enrichment: Sequence[Mapping[str, Any]],
):
    """Bind the evidence outside the index, excluding acquisition records."""
    files = row["resources"]
    editions = edition_labels(
        (*row["edition"], *(v for file in files for v in file["edition"]))
    )
    keys = sorted({(public_key(value), kind) for value, kind in identifiers})
    evidence = (
        row["remarks"],
        row["process_step"],
        row["repeated_descriptions"],
        editions,
        keys,
        [_file_evidence(file) for file in files],
        [entry["index_text"] for entry in enrichment],
    )
    # Lookup keys ignore case, but the citation keeps the DOI as printed.
    if citation := row["citation"]:
        evidence += (dict(citation),)
    return hashlib.sha256(canonical_json(evidence)).hexdigest()
