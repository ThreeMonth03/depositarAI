"""Check the entry of a CSV or PDF file at the source, before its download."""

import hashlib
import math
import re
from urllib.parse import urlsplit

from depositarai.site import SITE

# A server can resolve ".." and decode "%2F". Either can lead to another path
# than the one that was checked.
_OTHER_PATH = re.compile(r"(?i)\\|%5c|%2f|/(\.|%2e){1,2}(/|$)")


class SourceError(ValueError):
    """A fixed acquisition diagnostic suitable for an operator receipt."""

    @property
    def code(self):
        return str(self)


def _url_parts(url):
    """Parse URL syntax which no source policy or retry can make valid."""
    if type(url) is not str or not url:
        raise SourceError("document_source_url_malformed")
    if len(url) > 2048:
        raise SourceError("document_source_url_unsupported")
    try:
        url_bytes = url.encode("utf-8")
        parts = urlsplit(url)
        port = parts.port
    except (UnicodeError, ValueError):
        raise SourceError("document_source_url_malformed") from None
    # Python before 3.12 reads "+443" or non-ASCII digits as a port, so check
    # the literal text instead.
    port_text = parts.netloc.rpartition("@")[2].rpartition("]")[2]
    if re.fullmatch(r"[0-9]*", port_text.partition(":")[2]) is None or any(
        ord(character) <= 32 or ord(character) == 127 for character in url
    ):
        raise SourceError("document_source_url_malformed")
    return parts, port, url_bytes


def _source_url_bytes(url):
    """Admit one public source URL without changing its identity bytes."""
    parts, port, url_bytes = _url_parts(url)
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
    ):
        raise SourceError("document_source_url_unsupported")
    return url_bytes


def source_identity(resource):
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
