"""Take contact details out of the records of a CKAN site.

The website's image has no SQLite, so this stays apart from `export`.
"""

import re
from typing import Any

# Contact persons stay out, whatever a site calls the field.
_PERSONAL = re.compile(
    r"contact|maintainer|e-?mail|phone|creator_user_id", re.IGNORECASE
)
_EMAIL = re.compile(
    r"[A-Za-z0-9._%+-]{1,64}+[@＠][A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"
)
# International numbers, Taiwanese numbers, and any number after a word such
# as "tel". Document numbers after 第 and parts of links or DOIs stay.
_PHONE = re.compile(
    r"""
    (?<![\w./=-]) \+\d{1,3} (?:[-\ ()]{0,2}\d){7,12} (?![\w-])
    | (?<![\w./=\#-]) (?<!\w:) (?<!第) (?<!第\ )
      (?: 09\d\d[-\ ]?\d{3}[-\ ]?\d{3}
        | \(0\d{1,3}\)\ ?\d{2,4}[-\ ]?\d{3,4}
        | 0[1-9]\d{0,2}-\d{3,4}[-\ ]?\d{3,4} )
      (?![\w-])
    | (?: (?<=電話) | (?<=手機) | (?<=傳真)
        | (?<=tel) | (?<=fax) | (?<=phone) )
      [:：.〆\ ]{0,3} \(?\d (?:[-()\ ]{0,2}\d){6,11} (?!\w)
    """,
    re.ASCII | re.IGNORECASE | re.VERBOSE,
)

# What a text has where a contact or its end was taken out. An address in an
# unusual form goes with it, and so does a last word that can be incomplete.
_GAP = re.compile(
    r"\0|\[[a-z -]{1,20} removed\]|[!-~]{0,64} ?[@＠] ?[!-~]{0,64}"
    r"|[\d ()+-]{0,20}[!-~]{0,64}\.\.\.\[truncated\]"
)


def _without_contacts(value: str, email: str, phone: str):
    # SQLite refuses half of a surrogate pair.
    value = value.encode("utf-8", "replace").decode("utf-8")
    return _PHONE.sub(phone, _EMAIL.sub(email, value))


def citation_text(value: str, *, version: bool = False):
    """Omit contact details without crediting the export's redaction labels."""
    # A numbered edition can look like a phone number. Only accept the
    # entire edition code here, never the same pattern in a person’s name.
    if version and re.fullmatch(r"[0-9]{2}-[0-9]{4}-[0-9]{3}", value):
        return value
    clean = _without_contacts(value, "", "").strip()
    if "@" in clean or "...[truncated]" in clean:
        return ""
    if clean != value:
        return clean.strip(" ,;:")
    return clean


def between_contacts(value: str) -> list[str]:
    """Return the pieces of a text that no contact detail interrupts."""
    return _GAP.split(_without_contacts(value, "\0", "\0"))


def public_value(value: Any) -> Any:
    """Drop empty values, contact fields, e-mail addresses and phones."""
    if isinstance(value, str):
        return _without_contacts(
            value, "[e-mail removed]", " [phone number removed]"
        )
    if isinstance(value, list):
        return [public_value(item) for item in value]
    if isinstance(value, dict):
        return {
            public_value(key): public_value(item)
            for key, item in value.items()
            if item not in (None, "", [], {}) and not _PERSONAL.search(key)
        }
    return value
