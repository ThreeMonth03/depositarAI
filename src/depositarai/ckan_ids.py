"""CKAN dataset and resource identifiers."""

import re
from typing import Any

from depositarai.serialization import strict_json

UUID_PATTERN = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
CKAN_UUID = re.compile(UUID_PATTERN)
_DOI_START = r"10\.[0-9]{4,9}/"
_DOI_SUFFIX = r"[A-Za-z0-9._/%~+;()-]"
DOI_TEXT = _DOI_START + _DOI_SUFFIX + "+"

# Only a physical line break can join two pieces. A space may introduce
# another word, and the usual query normalization folds both to a space.
_WRAP = r"[ \t]*(?:\r\n?|\n)[ \t]*"
_BREAK = rf"(?:{_WRAP})?"
_WRAPPED_DOI = re.compile(
    rf"10\.{_BREAK}(?:[0-9]{_BREAK}){{4,9}}/{_DOI_SUFFIX}*"
    rf"(?:{_WRAP}(?!{_DOI_START}){_DOI_SUFFIX}+)*"
)


def join_wrapped_dois(text: str):
    return _WRAPPED_DOI.sub(lambda m: "".join(m[0].split()), text)


def _dataset_item(item: Any):
    if not isinstance(item, dict) or item.get("type") != "dataset":
        return None
    if item.keys() - {
        "type",
        "id",
        "title",
        "URL",
        "publisher",
        "author",
        "version",
        "DOI",
        "accessed",
    }:
        return None
    if not all(isinstance(item.get(k), str) for k in ("id", "title", "URL")):
        return None
    if not item["title"].strip() or "/dataset/" not in item["URL"]:
        return None
    return item["id"] if CKAN_UUID.fullmatch(item["id"]) else None


def citation_id(text: str):
    """Read the ID of a single CSL dataset, treating its fields as metadata.

    The catalog must still verify the ID. Bound the file separately from
    the question because several public fields can each hold 512 characters.
    """
    if len(text) > 16_384 or not text.lstrip().startswith(("[", "{")):
        return None
    try:
        value = strict_json(text.encode())
    except (ValueError, RecursionError):
        return None
    if isinstance(value, list) and len(value) == 1:
        value = value[0]
    return _dataset_item(value)
