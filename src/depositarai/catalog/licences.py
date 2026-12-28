"""Name the licence of a dataset in the same way wherever it is shown."""

import re
from collections.abc import Mapping
from typing import Any

from .choices import CHOICES, Text

LICENCE = next(choice for choice in CHOICES if choice.name == "licence")


def card_licence(
    document: Mapping[str, Any], metadata: Mapping[str, Any]
) -> dict[str, str] | None:
    """Return the known ID or the publisher's words, including a CC version.

    The values are those of the licence filter, so a card never names a
    licence that the filter doesn't see. Without a value it is None.
    """
    # A group stands for several licences, so the licence itself goes first.
    value = min(
        metadata.get("licence", ()),
        key=lambda label: label in LICENCE.groups,
        default=None,
    )
    if value is None:
        return None
    title = document["license_title"]
    if value in LICENCE.value_labels:
        # CKAN's CC BY IDs name the family, but the title can name an edition.
        if value.startswith("cc-by"):
            label = LICENCE.value_labels[value].en.replace(" ", "[ -]")
            if re.fullmatch(
                rf"{label} \d+\.\d+(?: International)?", title, re.I
            ):
                return {"text": title}
        return {"id": value}
    return {"text": title or value}


def licence_name(licence: Mapping[str, str]):
    """Return the words that a card shows for its licence."""
    if "id" in licence:
        return LICENCE.value_labels[licence["id"]]
    return Text(licence["text"], licence["text"])
