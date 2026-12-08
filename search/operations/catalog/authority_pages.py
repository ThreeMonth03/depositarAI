"""Capture and compare the exact HTTP inputs to a verified projection scan."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re

from search.operations.catalog import projection
from search.operations.shared import phase_timer


# OpenSearch emits the top-level timing first. Preserve all other bytes,
# including metadata, shard failures, hit order, fields and numeric spellings.
_TOOK = re.compile(rb'\A\{"took":(?:0|[1-9][0-9]{0,18}),')


class PagesChanged(ValueError):
    """The live scan did not match the previously validated inputs."""


@dataclass
class Page:
    expected: str | None = None
    observed: str | None = None

    def matches(self, raw):
        prefix = _TOOK.match(raw)
        digest = hashlib.sha256(b"timed:" if prefix else b"raw:")
        digest.update(memoryview(raw)[prefix.end() if prefix else 0 :])
        self.observed = digest.hexdigest()
        if self.expected is not None and self.observed != self.expected:
            raise PagesChanged()
        return self.expected is not None


class Capture:
    """Record requests and wire digests while the existing verifier runs."""

    def __init__(self, client):
        self.client = client
        self.pages = []

    def request(self, method, path, payload=None):
        page = Page()
        result = self.client.request(method, path, payload, page=page)
        self.pages.append([method, path, payload, page.observed])
        return result


def inventory_requests(bundle, index):
    """Plan the complete projection scan from the verified bundle."""
    mapping = ("GET", f"/{index}/_mapping", None)
    yield mapping
    for start in range(0, len(bundle.documents), projection.PAGE_SIZE):
        yield (
            "POST",
            f"/{index}/_search",
            {
                "from": start,
                "size": projection.PAGE_SIZE,
                "sort": [{"url": "asc"}],
                "track_total_hits": True,
                "seq_no_primary_term": True,
                "_source": list(projection.SOURCE_FIELDS),
                "query": {"match_all": {}},
            },
        )
    yield mapping


@phase_timer.timed("query_projection_witness")
def recheck(client, pages, bundle, index):
    """Compare each independently planned request and its live response."""
    requests = list(inventory_requests(bundle, index))
    if type(pages) is not list or len(pages) != len(requests):
        raise PagesChanged()
    for request, saved in zip(requests, pages):
        if (
            type(saved) is not list
            or len(saved) != 4
            or not projection.same_json(list(request), saved[:3])
            or type(saved[3]) is not str
        ):
            raise PagesChanged()
        digest = saved[3]
        page = Page(expected=digest)
        status, _ = client.request(*request, page=page)
        if status != 200 or page.observed != digest:
            raise PagesChanged()
