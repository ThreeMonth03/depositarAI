"""Check a public CSV or PDF entry and bind it to its source URL."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from depositarai.site import SITE

# A client can resolve "..", and a server can decode "%2F". Either can lead to
# another path than the one that was checked.
_OTHER_PATH = re.compile(r"(?i)\\|%5c|%2f|/(\.|%2e){1,2}(/|$)")


class SourceError(ValueError):
    """The file entry or its URL is invalid."""


def _source_url_bytes(url: str | None):
    """Return the bytes of a direct HTTPS link to a file of the source site."""
    error = SourceError("document_source_url_unsupported")
    if type(url) is not str or len(url) > 2048:
        raise error
    try:
        url_bytes = url.encode("utf-8")
        parts = urlsplit(url)
        port = parts.port
    except (UnicodeError, ValueError):
        raise error from None
    site = urlsplit(SITE.address)
    if not (
        parts.scheme == "https"
        and parts.hostname == site.netloc
        and port in (None, 443)
        and parts.username is None
        and parts.password is None
        and not parts.query
        and not parts.fragment
        and parts.path.startswith(site.path + "/")
        and not _OTHER_PATH.search(parts.path)
        and not re.search(r"[\x00-\x20\x7f]", url)
    ):
        raise error
    return url_bytes


def source_identity(resource: Mapping[str, Any] | None):
    """Bind reuse to this resource's declared source, not a whole catalog."""
    if type(resource) is not dict:
        raise SourceError("document_source_metadata_invalid")
    url_bytes = _source_url_bytes(resource.get("url"))
    identifier, modified, declared_format = (
        resource.get("id"),
        resource.get("last_modified"),
        resource.get("format"),
    )
    if (
        type(identifier) is not str
        or not 1 <= len(identifier) <= 128
        or any(ord(character) < 32 for character in identifier)
        or type(declared_format) is not str
        or len(declared_format) > 128
        or declared_format.strip().upper() not in {"CSV", "PDF"}
        or modified is not None
        and (type(modified) is not str or len(modified) > 128)
    ):
        raise SourceError("document_source_metadata_invalid")
    try:
        identifier.encode("utf-8")
        if modified is not None:
            modified.encode("utf-8")
    except UnicodeError:
        raise SourceError("document_source_metadata_invalid") from None
    if modified is not None and any(
        ord(character) < 32 for character in modified
    ):
        raise SourceError("document_source_metadata_invalid")
    size = resource.get("size")
    if size is not None and (
        type(size) not in (int, float)
        or type(size) is float
        and not math.isfinite(size)
        or size < 0
    ):
        raise SourceError("document_source_metadata_invalid")
    return {
        "resource_id": identifier,
        "source_url_sha256": hashlib.sha256(url_bytes).hexdigest(),
        "format": declared_format.strip().upper(),
        "declared_size": size,
        "declared_last_modified": modified,
    }
