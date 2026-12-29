"""Name the licence of a dataset in the same way wherever it is shown."""

import re
from collections.abc import Mapping
from typing import Any

from .choices import CHOICES, Text
from .names import one_of, territories
from .policy import catalog_label

LICENCE = next(choice for choice in CHOICES if choice.name == "licence")

_CC_NAMES = {
    "cc-by": "Attribution",
    "cc-by-sa": "Attribution[ -]Share-?Alike",
    "cc-by-nc-sa": "Attribution[ -]Non-?Commercial[ -]Share-?Alike",
}
# Other words can be a further condition, such as "NoDerivs".
_CC_PORT = one_of(
    ["International", "Unported", "Generic", "Taiwan", *territories("en")]
)


def _edition(value: str, title: str):
    """Keep an edition only when the full title agrees with the ID."""
    if value not in _CC_NAMES or not catalog_label(title):
        return False
    short = LICENCE.value_labels[value].en.replace(" ", "[ -]")
    long = f"Creative Commons {_CC_NAMES[value]}"
    return re.fullmatch(
        rf"(?:{short} \d+\.\d+(?: International)?"
        rf"|{long} \d+\.\d+(?: {_CC_PORT})?)",
        title,
        re.I,
    )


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
        if _edition(value, title):
            return {"text": title}
        return {"id": value}
    return {"text": title or value}


def licence_name(licence: Mapping[str, str]):
    """Return the words that a card shows for its licence."""
    if "id" in licence:
        return LICENCE.value_labels[licence["id"]]
    return Text(licence["text"], licence["text"])
