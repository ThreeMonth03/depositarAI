"""Project browser response fields at the website boundary."""

import hmac
import json
from pathlib import Path
import re

from search.secrets import read_secret
from search.serialization import strict_json


_FIELDS = strict_json(
    (
        Path(__file__).resolve().parents[2]
        / "web/src/search/public-fields.json"
    ).read_bytes()
)
_WARNINGS = _FIELDS["warningCodes"]
_HEADERS = frozenset(_FIELDS["responseHeaders"])
_CONDITION_TOOLS = "x-search-condition-tools"
_LEGACY_REVISION = "x-bff-revision"


def _project(value, fields):
    if isinstance(fields, str):
        return _project(value, _FIELDS[fields])
    if value is None:
        return None
    if fields is True:
        return value if type(value) in (str, int, float, bool) else None
    if isinstance(fields, list):
        return (
            [_project(item, fields[0]) for item in value]
            if isinstance(value, list)
            else None
        )
    if not isinstance(value, dict):
        return None
    return {
        name: _project(value[name], child)
        for name, child in fields.items()
        if name in value
    }


def public_fields(name, value):
    """Retain the named response shape, including nested fields."""
    return _project(value, _FIELDS[name])


def filter_headers(headers, version=None):
    """Keep browser HTTP metadata and the entrance's quota-refund proof."""
    for name in list(headers):
        if name.lower() not in _HEADERS or name.lower() == _LEGACY_REVISION:
            del headers[name]
    if version and _LEGACY_REVISION in _HEADERS:
        headers[_LEGACY_REVISION] = version
    if _CONDITION_TOOLS in headers:
        try:
            value = strict_json(headers[_CONDITION_TOOLS].encode("ascii"))
            if not isinstance(value, dict):
                raise ValueError("invalid condition tools")
            headers[_CONDITION_TOOLS] = json.dumps(
                public_fields("conditionTools", value), separators=(",", ":")
            )
        except (ValueError, RecursionError):
            del headers[_CONDITION_TOOLS]


def data_version(manifest, key):
    """Identify one catalog under the site's private service key."""
    if not isinstance(manifest, str) or not re.fullmatch(
        r"[a-f0-9]{64}", manifest
    ):
        return None
    return (
        "data-"
        + hmac.digest(
            bytes.fromhex(key),
            b"depositar-public-data-v1:" + manifest.encode("ascii"),
            "sha256",
        ).hex()[:24]
    )


def _browser_search(search, key_file):
    search = search.copy()
    # Older committed replies can contain the full private result.
    catalog = search.get("catalog_manifest_sha256")
    search.pop("data_version", None)
    try:
        version = data_version(catalog, read_secret(key_file))
    except (OSError, ValueError):
        version = None
    if version is not None:
        search["data_version"] = version
    # The old export requires a 64-digit value in this slot.
    search["catalog_manifest_sha256"] = (
        version.removeprefix("data-").ljust(64, "0") if version else ""
    )
    search["filter_scope"] = "none"
    search["warnings"] = list(
        dict.fromkeys(
            _WARNINGS[warning]
            for warning in search.get("warnings", [])
            if isinstance(warning, str) and warning in _WARNINGS
        )
    )
    return search


def browser_turn(value, key_file):
    """Project a live or recovered reply without mutating its stored result."""
    result = value["result"].copy()
    search = result.get("search")
    result["revision"] = ""
    if isinstance(search, dict):
        result["search"] = _browser_search(search, key_file)
        result["revision"] = result["search"].get("data_version", "")
    return public_fields("turn", {**value, "result": result})
