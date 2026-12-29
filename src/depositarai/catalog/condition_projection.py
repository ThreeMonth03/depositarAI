"""Project sealed records into the evidence used by search conditions."""

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any

from . import coverage, formats, spatial, steps
from .choices import CKAN_CHOICES, Choice
from .document import checked_labels
from .errors import BundleError
from .metadata import ARRAY_LIMITS, STRING_LIMITS
from .rows import VerifiedRow


def _resource_evidence(
    corpus: Mapping[str, Any], contexts: Sequence[Mapping[str, Any]]
) -> tuple[Mapping[str, Any], ...]:
    """Derive each resource's per-source format evidence from sealed data.

    Content evidence comes only from a validated resource profile: the
    pinned extractor read that resource's bytes as CSV or PDF.
    """
    profiled = {
        context["resource_id"]: context["format"] for context in contexts
    }
    evidence = []
    for resource in corpus["resources"]:
        if not isinstance(resource, Mapping):
            raise BundleError("condition metadata shape is invalid")
        try:
            value = formats.format_evidence(
                resource, profiled.get(resource.get("id"))
            )
        except ValueError:
            raise BundleError("condition metadata shape is invalid") from None
        if value["extensions"] is not None:
            value["extensions"] = tuple(value["extensions"])
        evidence.append(MappingProxyType(value))
    return tuple(evidence)


def choice_labels(
    corpus: Mapping[str, Any],
    document: Mapping[str, Any],
    source: Mapping[str, Any],
    choice: Choice,
) -> tuple[str, ...]:
    name = choice.source.rpartition(".")[2]
    if name in ARRAY_LIMITS:
        values = checked_labels(
            corpus[name],
            maximum_items=ARRAY_LIMITS[name],
            maximum_chars=STRING_LIMITS["list_item"],
        )
        if not all(values):
            raise BundleError("empty catalog condition label")
    else:
        # The document has a checked copy of a single text.
        values = [document[choice.source.replace(".", "_")]]
    clean = choice.declared_labels(source)
    groups = choice.declared_groups(source)
    return (*(value for value in values if value in clean), *groups)


def condition_entry(
    row: VerifiedRow, *, recipe_version: int | None
) -> Mapping[str, Any]:
    corpus = row.corpus
    # Validates each resource as a mapping before names are read.
    evidence = _resource_evidence(corpus, row.document["resource_context"])
    if not isinstance(corpus.get("temporal"), dict):
        raise BundleError("condition metadata shape is invalid")
    file_years = coverage.file_years
    if (recipe_version or 0) >= 7:
        file_years = coverage.filename_years
    return MappingProxyType(
        {
            "temporal": MappingProxyType(dict(corpus["temporal"])),
            "title": corpus["title"],
            "remarks": corpus["remarks"],
            "keywords": tuple(corpus.get("keywords", ())),
            **(
                {"extent": spatial.freeze_extent(corpus["extent"])}
                if "extent" in corpus
                else {}
            ),
            "spatial_issues": tuple(corpus.get("spatial_issues", ())),
            **{
                step.field: spatial.freeze_extent(corpus[step.field])
                for step in steps.STEPS
                if step.field in corpus
            },
            "resource_formats": tuple(corpus["resource_formats"]),
            **{
                choice.name: choice_labels(
                    corpus, row.document, row.source, choice
                )
                for choice in CKAN_CHOICES
            },
            "resource_evidence": evidence,
            "resource_names": tuple(
                (name, fmt)
                for resource in corpus["resources"]
                if "@" not in (name := resource["name"])
                and "@" not in (fmt := resource["format"])
            ),
            # Reuse the bounded corpus strings. A later file can be the
            # first usable description after contact removal.
            "resource_descriptions": tuple(
                (file["id"], file["name"], file["description"])
                for file in corpus["resources"]
                if file["description"]
            ),
            # The latest CSV is the latest file that a card calls CSV.
            "dated_versions": coverage.dated_versions(
                corpus["url"],
                [
                    {**file, "format": formats.display_format(found) or ""}
                    for file, found in zip(
                        corpus["resources"], evidence, strict=True
                    )
                ],
            ),
            "file_years": file_years(
                [resource.get("name") for resource in corpus["resources"]],
                corpus.get("metadata_modified"),
            ),
            "title_coverage": coverage.title_coverage(
                corpus.get("title"), corpus.get("metadata_modified")
            ),
        }
    )
