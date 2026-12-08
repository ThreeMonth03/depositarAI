"""Interpret the existing read-only website health and homepage contracts."""

import re

from search.serialization import strict_json


ASSET_MIME_TYPES = {
    "css": frozenset({"text/css"}),
    "js": frozenset({"text/javascript", "application/javascript"}),
}
DOCUMENT_LIMIT = 256 * 1024


def health_ok(body):
    try:
        return strict_json(body) == {"status": "ok"}
    except (ValueError, RecursionError):
        return False


def homepage_assets(body):
    if b'<div id="root"></div>' not in body:
        raise ValueError("root_missing")
    paths = sorted(
        {
            path.decode("ascii")
            for path in re.findall(
                rb'(?:src|href)="(/assets/[A-Za-z0-9_-]+\.(?:js|css))"', body
            )
        }
    )
    if {path.rsplit(".", 1)[1] for path in paths} != ASSET_MIME_TYPES.keys():
        raise ValueError("assets_missing")
    return paths


def asset_error(response, kind):
    """Validate the headers and one byte of a referenced website asset."""
    if response.status != 200:
        return "http_status"
    mime = response.getheader("Content-Type", "").split(";", 1)[0]
    if mime.strip().lower() not in ASSET_MIME_TYPES[kind]:
        return "asset_mime"
    if not response.read(1):
        return "asset_empty"
    return None
