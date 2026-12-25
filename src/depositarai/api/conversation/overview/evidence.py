"""Select the summary's datasets and project their catalog records."""

from collections.abc import Mapping, Sequence
from typing import Any

from depositarai.api.retrieval.metadata import card_coverage
from depositarai.api.shared.catalog import withdrawals
from depositarai.api.shared.config import Settings
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.formats import canonical_format
from depositarai.eligibility import EligibilityError

from .publisher_text import (
    clean_publisher_label,
    clean_publisher_text,
    without_contacts,
)

MAX_TITLE_CHARS = 500


def require_eligible(dataset_ids: Sequence[str], settings: Settings):
    if not withdrawals(settings).ids.isdisjoint(dataset_ids):
        raise EligibilityError("overview dataset is withdrawn")


def select_datasets(
    dataset_ids: Sequence[str], bundle: CatalogBundle, settings: Settings
):
    """Return the model's view of each requested dataset, in card order."""
    documents = {
        document["dataset_id"]: document for document in bundle.documents
    }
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
):
    """Project one sealed catalog document and its condition metadata into
    bounded model input."""
    temporal = conditions["temporal"]
    if conditions.get("title_coverage"):
        temporal = card_coverage(conditions)
    return {
        "number": number,
        "title": without_contacts(document["title"][:MAX_TITLE_CHARS]),
        "organization": clean_publisher_label(document["organization_title"]),
        "description": clean_publisher_text(document["notes"], 600),
        "coverage": {
            "start": temporal["start"],
            "end": temporal["end"],
            "source": temporal.get("source", "metadata"),
        },
        "file_years": sorted(conditions["file_years"]),
        "formats": _formats(document["resource_formats"]),
        "tags": [clean_publisher_label(tag) for tag in document["tags"][:12]],
        "resources": [
            {
                "name": clean_publisher_label(resource["name"], 120),
                "format": resource["format"],
                "columns": [
                    clean_publisher_label(column)
                    for column in resource["columns"][:16]
                ],
                "excerpt": clean_publisher_text(resource["excerpt"], 200),
            }
            for resource in document["resource_context"][:3]
        ],
    }


def _formats(labels: Sequence[str]):
    """Return all known formats and the first of the other labels."""
    known = dict.fromkeys(filter(None, map(canonical_format, labels)))
    others = [label for label in labels if not canonical_format(label)]
    return [*known, *map(clean_publisher_label, others[:12])]
