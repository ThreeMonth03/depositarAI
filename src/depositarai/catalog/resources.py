"""Public CKAN links, resource cards and edition labels.

Shared by the catalog, retrieval, the reranker's passages and public cards.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from typing import Any, Optional
from urllib.parse import quote, unquote

from depositarai.ckan_ids import CKAN_UUID
from depositarai.serialization import mutable_json
from depositarai.site import SITE

MAX_RESOURCES = 3
MAX_COLUMNS = 32
MAX_CSV_COLUMNS = 256
MAX_HEADER_LINE = 16 * 1024**2
MAX_CHECKED_LINE = 64
CSV_ENCODINGS = frozenset(
    {
        "utf-8",
        "utf-8-sig",
        "utf-16",
        "utf-16-le",
        "utf-16-be",
        "cp950",
        "utf-32",
    }
)
CSV_SEPARATORS = (",", ";", "\t")
MAX_ROW_CHARS = 320
MAX_COLUMN_CHARS = 128
MAX_COLUMN_TOTAL_CHARS = 2048
MAX_EXCERPT_CHARS = 320
MAX_RESOURCE_NAME_CHARS = 160
MAX_INDEX_TEXT_CHARS = 8192
MAX_URL_CHARS = 2048
MAX_SLUG_CHARS = 256
DATASET_URL_PREFIX = SITE.address + "/dataset/"
PUBLISHER_URL_PREFIX = SITE.address + "/organization/"
PUBLISHER_SLUG = re.compile(r"[a-z0-9_-]{2,100}")

_CONTEXT_FIELDS = {
    "resource_id",
    "name",
    "format",
    "url",
    "columns",
    "excerpt",
}


_ENDING = re.compile(r"(?:\[([^\[\]]+)\]|\(([^()]+)\))\s*\Z")


def split_column(header: str) -> tuple[str, str]:
    """Return the name and the literal contents of its final brackets."""
    text = unicodedata.normalize("NFKC", header)
    if match := _ENDING.search(text):
        name = text[: match.start()].rstrip()
        if name:
            return name, (match[1] or match[2]).strip()
    return text, ""


def is_active(item: Mapping[str, Any]) -> bool:
    """CKAN omits the state on some active files."""
    return item.get("state", "active") == "active"


def resource_text(value: Any, maximum: int, *, required: bool = False) -> str:
    if (
        type(value) is not str
        or len(value) > maximum
        or (required and not value.strip())
        or unicodedata.normalize("NFKC", value) != value
        or "@" in value
        or any(
            unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in value
        )
    ):
        raise ValueError("invalid resource context text")
    return value


def _uuid(value: Any) -> str:
    if type(value) is not str or CKAN_UUID.fullmatch(value) is None:
        raise ValueError("invalid resource UUID")
    return value


def canonical_dataset_url(slug: Any) -> str:
    """Return the only public link that a dataset with this name has."""
    name = resource_text(slug, MAX_SLUG_CHARS, required=True)
    if name in {".", ".."}:
        raise ValueError("invalid name in a link")
    return DATASET_URL_PREFIX + quote(name, safe="")


def is_dataset_url(value: Any, slug: Any) -> bool:
    """Tell whether a link is exactly the one of the dataset."""
    try:
        return type(value) is str and value == canonical_dataset_url(slug)
    except ValueError:
        return False


def publisher_url(slug: Any) -> Optional[str]:
    """Return the page of a publisher, or None without a usable name."""
    if not isinstance(slug, str) or not PUBLISHER_SLUG.fullmatch(slug):
        return None
    return PUBLISHER_URL_PREFIX + slug


def is_publisher_url(value: str) -> bool:
    """Tell whether a link is exactly the one of a publisher."""
    slug = value.removeprefix(PUBLISHER_URL_PREFIX)
    return value == publisher_url(slug)


def resource_url(dataset_url: str, resource_id: str) -> str:
    """Return the canonical public CKAN landing URL, never a download URL."""
    return _landing_url(dataset_url, _uuid(resource_id))


def _landing_url(dataset_url: str, resource_id: str) -> str:
    resource_text(dataset_url, MAX_URL_CHARS, required=True)
    slug = unquote(dataset_url.removeprefix(DATASET_URL_PREFIX))
    if not is_dataset_url(dataset_url, slug):
        raise ValueError("invalid dataset landing URL")
    result = dataset_url + "/resource/" + resource_id
    if len(result) > MAX_URL_CHARS:
        raise ValueError("resource landing URL exceeds limit")
    return result


def validate_csv_read(value: Any) -> dict[str, Any]:
    """Check the reader's settings before any column names are cleaned."""
    if type(value) is not dict or set(value) != {
        "encoding",
        "separator",
        "header_line",
        "column_count",
        "certain",
    }:
        raise ValueError("invalid CSV settings")
    encoding = value["encoding"]
    separator = value["separator"]
    line = value["header_line"]
    count = value["column_count"]
    if (
        type(encoding) is not str
        or encoding not in CSV_ENCODINGS
        or type(line) is not int
        or not 1 <= line <= MAX_HEADER_LINE
        or type(count) is not int
        or not 1 <= count <= MAX_CSV_COLUMNS
        or type(value["certain"]) is not bool
        or (separator is None) != (count == 1)
        or (separator is not None and separator not in CSV_SEPARATORS)
    ):
        raise ValueError("invalid CSV settings")
    if value["certain"] and (
        line > MAX_CHECKED_LINE
        or encoding in {"cp950", "utf-32"}
        or separator is None
    ):
        raise ValueError("unconfirmed CSV settings")
    return dict(value)


def _csv_layout(value: Any, columns: list[str]) -> dict[str, Any]:
    if type(value) is not dict:
        raise ValueError("invalid CSV layout")
    fields = dict(value)
    positions = fields.pop("positions", None)
    settings = validate_csv_read(fields)
    if (
        type(positions) is not list
        or len(positions) != len(columns)
        or not all(
            type(n) is int and 1 <= n <= settings["column_count"]
            for n in positions
        )
        or positions != sorted(set(positions))
    ):
        raise ValueError("invalid CSV positions")
    return {**settings, "positions": list(positions)}


def _csv_details(
    item: dict[str, Any], columns: list[str], *, card: bool
) -> dict[str, Any]:
    extra = item.keys() - _CONTEXT_FIELDS
    if not extra:
        return {}
    allowed = {"csv_layout", "one_row"} if card else {"csv_layout"}
    if item["format"] != "CSV" or extra - allowed:
        raise ValueError("invalid resource context fields")
    details = {}
    if "csv_layout" in item:
        details["csv_layout"] = _csv_layout(item["csv_layout"], columns)
    if "one_row" in item:
        details["one_row"] = resource_text(
            item["one_row"], MAX_ROW_CHARS, required=True
        )
    return details


def validate_resource_context(
    value: Any, *, card: bool = False
) -> list[dict[str, Any]]:
    """Validate the closed public schema; return an independent JSON copy."""
    if type(value) is not list or len(value) > MAX_RESOURCES:
        raise ValueError("invalid resource context list")
    output: list[dict[str, Any]] = []
    identifiers = []
    for item in value:
        if type(item) is not dict or not item.keys() >= _CONTEXT_FIELDS:
            raise ValueError("invalid resource context fields")
        identifier = _uuid(item["resource_id"])
        name = resource_text(item["name"], MAX_RESOURCE_NAME_CHARS)
        file_format = item["format"]
        if type(file_format) is not str or file_format not in {"CSV", "PDF"}:
            raise ValueError("unsupported resource context format")
        url = resource_text(item["url"], MAX_URL_CHARS, required=True)
        suffix = "/resource/" + identifier
        if _landing_url(url[: -len(suffix)], identifier) != url:
            raise ValueError("invalid resource landing URL")
        columns = item["columns"]
        if type(columns) is not list or len(columns) > MAX_COLUMNS:
            raise ValueError("invalid resource columns")
        columns = [
            resource_text(column, MAX_COLUMN_CHARS, required=True)
            for column in columns
        ]
        if sum(map(len, columns)) > MAX_COLUMN_TOTAL_CHARS:
            raise ValueError("resource columns exceed total limit")
        excerpt = resource_text(item["excerpt"], MAX_EXCERPT_CHARS)
        if (file_format == "CSV" and (excerpt or not columns)) or (
            file_format == "PDF" and (columns or not excerpt.strip())
        ):
            raise ValueError("resource context disagrees with its format")
        output.append(
            {
                "resource_id": identifier,
                "name": name,
                "format": file_format,
                "url": url,
                "columns": columns,
                "excerpt": excerpt,
                **_csv_details(item, columns, card=card),
            }
        )
        identifiers.append(identifier)
    if identifiers != sorted(set(identifiers)):
        raise ValueError("resource contexts must have unique sorted UUIDs")
    return output


def card_resources(value: Any) -> list[dict[str, Any]]:
    """Read a sealed document or a card without sharing nested containers."""
    if isinstance(value, tuple):
        value = mutable_json(value)
    return validate_resource_context(value, card=True)


def edition_labels(values: Iterable[str | int]) -> list[str]:
    return sorted(
        {
            unicodedata.normalize("NFKC", str(value)).casefold().strip()
            for value in values
            if type(value) in (str, int) and str(value).strip()
        }
    )
