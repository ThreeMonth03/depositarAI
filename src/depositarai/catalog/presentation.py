"""Fields read by the API from the corpus and the original records."""

import hashlib
import re
from types import MappingProxyType
from typing import Any

from depositarai.eligibility import DATASET_ID
from depositarai.serialization import canonical_json
from depositarai.site import SITE

from .display import edition_labels, file_urls
from .metadata import STRING_LIMITS

DOI_TEXT = r"10\.[0-9]{4,9}/[a-z0-9._/%~+;()-]+"
_DOI = re.compile(DOI_TEXT, re.I | re.ASCII)
DOI_WRAPPER = r"(?:https?://(?:dx\.)?doi\.org/|doi:)"
_DOI_PREFIX = re.compile("^" + DOI_WRAPPER, re.I)
_ARK = re.compile(r"ark:/?[0-9]+/[a-z0-9._/%~+-]+", re.I | re.ASCII)


def public_key(value):
    if DATASET_ID.fullmatch(value.lower()):
        return value.lower()
    if value.startswith(SITE.address + "/dataset/"):
        return value.removeprefix(SITE.address)
    doi = _DOI_PREFIX.sub("", value, count=1)
    return doi.lower() if _DOI.fullmatch(doi) else value


def declared_identifiers(source):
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


def _resource_identity(resource):
    return str(resource.get("id") or "").strip().casefold() or (
        resource.get("name") or "",
        resource.get("url") or "",
    )


def _display_string(value, limit):
    return value if isinstance(value, str) and len(value) <= limit else None


def _display_editions(raw):
    return tuple(
        value
        for field in ("version", "edition")
        if type(value := raw.get(field)) in (str, int)
        and len(str(value)) <= STRING_LIMITS["list_item"]
    )


def _display_resource(resource, raw):
    return MappingProxyType(
        {
            **resource,
            "file_name": _display_string(
                raw.get("file_name"), STRING_LIMITS["resource_name"]
            ),
            "edition": _display_editions(raw),
            "alternate_urls": tuple(
                _display_string(raw.get(field), STRING_LIMITS["resource_url"])
                for field in ("original_url", "ckan_url", "cache_url")
            ),
        }
    )


def display_row(row, source) -> MappingProxyType[str, Any]:
    original = {
        _resource_identity(resource): resource
        for resource in source.get("resources") or ()
    }
    resources = tuple(
        _display_resource(
            resource, original.get(_resource_identity(resource), {})
        )
        for resource in row["resources"]
    )
    return MappingProxyType(
        {
            "remarks": row["remarks"],
            "process_step": row["process_step"],
            "edition": _display_editions(source),
            "resources": resources,
        }
    )


def _file_evidence(resource):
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
        sorted(set(file_urls(resource))),
    )


def presentation_digest(corpus, source, enrichment):
    """Bind the evidence outside the index, excluding acquisition records."""
    row = display_row(corpus, source)
    files = row["resources"]
    editions = edition_labels(
        (*row["edition"], *(v for file in files for v in file["edition"]))
    )
    keys = sorted(
        {
            (public_key(value), kind)
            for value, kind in declared_identifiers(source)
        }
    )
    evidence = (
        row["remarks"],
        row["process_step"],
        editions,
        keys,
        [_file_evidence(file) for file in files],
        [entry["index_text"] for entry in enrichment],
    )
    return hashlib.sha256(canonical_json(evidence)).hexdigest()
