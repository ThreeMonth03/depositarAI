"""Answer how complete the description of one dataset is.

No model and no index takes part. The loaded catalog has all the facts.
"""

from depositarai.api.shared.catalog import sealed_bundle, withdrawals
from depositarai.api.shared.config import Settings
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import CatalogError
from depositarai.catalog.public_values import citation_text
from depositarai.conditions.completeness import completeness
from depositarai.eligibility import EligibilityError

from .wire.types import BothLanguages, CheckedItem, DatasetCheck, DatasetReply


def check_dataset(settings: Settings, identifier: str) -> DatasetReply:
    """Answer in the same way for every dataset that nobody may see."""
    try:
        bundle = sealed_bundle(settings)
        check = _check(bundle, identifier)
        # Read the list last, because it can change in the meantime.
        withdrawn = withdrawals(settings).ids
    except (CatalogError, OSError, EligibilityError):
        return DatasetReply(status="unavailable")
    if check is None or identifier in withdrawn:
        return DatasetReply(status="not_found")
    return DatasetReply(status="ok", check=check)


def _check(bundle: CatalogBundle, identifier: str):
    document = bundle.by_id.get(identifier)
    if document is None:
        return None
    result = completeness(
        document,
        bundle.condition_metadata[identifier],
        bundle.display[identifier],
    )
    result["items"] = {
        key: CheckedItem(
            state=item.state,
            words=BothLanguages(zh=item.words.zh, en=item.words.en),
            source=item.source,
        )
        for key, item in result["items"].items()
    }
    return DatasetCheck.model_validate(
        {
            "title": citation_text(document["title"]),
            "url": document["url"],
            "publisher": citation_text(document["organization_title"]),
            "modified": document["metadata_modified"][:10],
            "file_count": document["resource_count"],
            **result,
        }
    )
