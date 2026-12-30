"""Anonymous checks of whether catalogued datasets are still public.

One ``package_list`` request names every public dataset. Its count can
differ from ``package_search`` because they read different stores, so a
missing name only nominates a dataset; ``package_show`` by ID decides. Only
a definite answer counts: timeouts, server errors and odd bodies are
unknown and change nothing.
"""

from __future__ import annotations

import http.client
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping

from depositarai.catalog.build.codec import strict_json
from depositarai.site import SITE

from . import transport
from .errors import MetadataSourceError

ACTIONS = SITE.address + "/api/3/action/"
MAX_NAMES = 100000
REQUEST_SECONDS = 30
PUBLIC, NOT_FOUND, PRIVATE, UNKNOWN = (
    "public",
    "not_found",
    "private",
    "unknown",
)
GONE = frozenset({NOT_FOUND, PRIVATE})


def _get(action: str, query: Mapping[str, str], deadline: float):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise MetadataSourceError(
            "visibility deadline exceeded", code="timeout"
        )
    request = urllib.request.Request(
        ACTIONS + action + "?" + urllib.parse.urlencode(query),
        headers={
            "Accept": "application/json",
            "Accept-Encoding": "identity",
            "User-Agent": "depositar-public-visibility-check/1",
        },
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), transport.NoRedirect()
    )
    try:
        with opener.open(
            request, timeout=min(REQUEST_SECONDS, remaining)
        ) as response:
            raw = transport.response_body(
                response,
                deadline,
                "application/json",
                transport.MAX_PAGE_BYTES,
                bytearray(),
            )
    except http.client.HTTPException:
        raise MetadataSourceError("CKAN action failed") from None
    payload = strict_json(bytes(raw))
    if type(payload) is not dict or payload.get("success") is not True:
        raise MetadataSourceError("CKAN action failed")
    return payload.get("result")


class TooManyNamesError(MetadataSourceError):
    """The whole site's list exceeds the hourly check's limit."""

    def __init__(self, count: int):
        super().__init__(
            f"package_list returned {count:,} public names. "
            f"The hourly check can read at most {MAX_NAMES:,}, "
            "even with a filter.",
            code="source_incomplete",
        )


def public_names(deadline: float):
    """Return every public dataset name, or raise; never a partial list."""
    names = _get("package_list", {}, deadline)
    if (
        type(names) is not list
        or not names
        or any(type(name) is not str for name in names)
    ):
        raise MetadataSourceError(
            "invalid public dataset list", code="source_incomplete"
        )
    if len(names) > MAX_NAMES:
        raise TooManyNamesError(len(names))
    return frozenset(names)


def dataset_state(dataset_id: str, deadline: float):
    """Classify one dataset by ID; anything indefinite is ``UNKNOWN``."""
    try:
        value = _get("package_show", {"id": dataset_id}, deadline)
    except urllib.error.HTTPError as error:
        code = error.code
        error.close()
        return {404: NOT_FOUND, 403: PRIVATE}.get(code, UNKNOWN)
    except (OSError, ValueError):
        return UNKNOWN
    if type(value) is not dict or str(value.get("id")).lower() != dataset_id:
        return UNKNOWN
    if value.get("private") is True:
        return PRIVATE
    if value.get("state") == "deleted":
        return NOT_FOUND
    if value.get("private") is False and value.get("state") == "active":
        return PUBLIC
    return UNKNOWN
