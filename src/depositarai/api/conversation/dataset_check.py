"""Answer how complete the description of one dataset is.

No model and no index takes part now. The loaded catalog has all the facts.
For a missing entry, the reply can have a passage that a model found at night.
"""

from pathlib import Path

from pydantic import TypeAdapter

from depositarai.api.shared.catalog import sealed_bundle, withdrawals
from depositarai.api.shared.config import Settings
from depositarai.api.shared.model_service import answer_model
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import CatalogError
from depositarai.catalog.public_values import citation_text
from depositarai.conditions.completeness import completeness
from depositarai.conditions.found_facts import question
from depositarai.eligibility import EligibilityError

from .wire.types import (
    BothLanguages,
    CheckedItem,
    DatasetCheck,
    DatasetReply,
    FoundFact,
)

# A program writes this file at night. It has a few hundred bytes a dataset.
FILE_NAME = "answers.json"
MAX_FILE_BYTES = 4_000_000
_ANSWERS = TypeAdapter(dict[str, dict[str, str]])


def check_dataset(
    settings: Settings, identifier: str, *, found: bool = False
) -> DatasetReply:
    """Answer in the same way for every dataset that nobody may see.

    :param found: add the passages that a model found for missing entries.
    """
    try:
        bundle = sealed_bundle(settings)
        folder = settings.found_facts_root if found else None
        check = _check(bundle, identifier, folder)
        # Read the list last, because it can change in the meantime.
        withdrawn = withdrawals(settings).ids
    except (CatalogError, OSError, EligibilityError):
        return DatasetReply(status="unavailable")
    if check is None or identifier in withdrawn:
        return DatasetReply(status="not_found")
    return DatasetReply(status="ok", check=check)


def _quotes(folder: Path, digest: str):
    """Return the answer to a question, if the file is there and right."""
    try:
        with (folder / FILE_NAME).open("rb") as file:
            # A longer file is cut here, so it is no valid JSON either.
            answers = _ANSWERS.validate_json(file.read(MAX_FILE_BYTES))
    except (OSError, ValueError):
        return {}
    return answers.get(digest, {})


def _check(bundle: CatalogBundle, identifier: str, folder: Path | None = None):
    document = bundle.by_id.get(identifier)
    if document is None:
        return None
    metadata = bundle.condition_metadata[identifier]
    display = bundle.display[identifier]
    result = completeness(document, metadata, display)
    found = {}
    asked = question(document, metadata, display, result["missing"])
    if folder and asked:
        # The file can be altered, so check each quote again.
        found = asked.accepted(_quotes(folder, asked.digest(answer_model())))
    result["items"] = {
        key: CheckedItem(
            state=item.state,
            words=BothLanguages(zh=item.words.zh, en=item.words.en),
            source=item.source,
            found=FoundFact(**found[key]._asdict()) if key in found else None,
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
