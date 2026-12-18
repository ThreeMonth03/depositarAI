"""Interpret the existing read-only website health and homepage contracts."""

import re
from http.client import IncompleteRead

from search.serialization import strict_json

ASSET_MIME_TYPES = {
    "css": frozenset({"text/css"}),
    "js": frozenset({"text/javascript", "application/javascript"}),
}
LOOPBACK_PORT = 18083
DOCUMENT_LIMIT = 256 * 1024
ASSET_LIMIT = 4 * 1024 * 1024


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
    """Validate the status, MIME type and complete body of a website asset."""
    if response.status != 200:
        return "http_status"
    mime = response.getheader("Content-Type", "").split(";", 1)[0]
    if mime.strip().lower() not in ASSET_MIME_TYPES[kind]:
        return "asset_mime"
    return _asset_body_error(response)


def _asset_body_error(response):
    declared = response.getheader("Content-Length")
    expected = None
    if declared is not None:
        declared = declared.strip()
        if not declared.isascii() or not declared.isdecimal():
            return "asset_incomplete"
        try:
            expected = int(declared)
        except ValueError:
            return "body_limit"
        if expected > ASSET_LIMIT:
            return "body_limit"

    try:
        body = response.read(ASSET_LIMIT + 1)
    except IncompleteRead:
        return "asset_incomplete"
    if len(body) > ASSET_LIMIT:
        return "body_limit"
    # A bounded HTTPResponse.read can return early at EOF without raising.
    if expected is not None and len(body) != expected:
        return "asset_incomplete"
    if not body:
        return "asset_empty"
    return None
