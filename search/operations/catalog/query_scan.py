"""Read a large projected catalog in bounded, independent URL ranges."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import replace
import hashlib
import math
import multiprocessing
import os

from search.catalog.codec import _json_wire_copy
from search.operations.catalog import chunks, projection
from search.operations.catalog.transport import OpenSearchClient
from search.operations.shared import phase_timer, private_io


MIN_PARALLEL_DOCUMENTS = 1_000
MAX_WORKERS = 6
_stop = None


def _init_worker(stop):
    global _stop
    _stop = stop


class _RangeClient:
    """Adapt a verified full-index total to the local inventory range."""

    def __init__(self, client, count, documents, anchor):
        self.client = client
        self.count = count
        self.documents = documents
        self.anchor = anchor

    def request(self, method, path, payload, **kwargs):
        if _stop is not None and _stop.is_set():
            raise projection.ProjectionError(
                "catalog_projection_transport_failed"
            )
        start = payload["from"]
        page = dict(payload)
        del page["from"]
        page["size"] = min(page["size"], len(self.documents) - start)
        anchor = self.documents[start - 1]["url"] if start else self.anchor
        if anchor is not None:
            page["search_after"] = [anchor]
        status, response = self.client.request(method, path, page, **kwargs)
        if status != 200 or type(response) is not dict:
            return status, response
        hits = response.get("hits")
        if type(hits) is not dict or not projection.same_json(
            hits.get("total"), {"value": self.count, "relation": "eq"}
        ):
            return status, {**response, "hits": {}}
        return status, {
            **response,
            "hits": {
                **hits,
                "total": {"value": len(self.documents), "relation": "eq"},
            },
        }


def _digest(hashes):
    return hashlib.sha256(
        private_io.canonical(sorted(hashes.items()))
    ).hexdigest()


def _scan_range(settings, index, count, bundle, anchor):
    peer, ca, password, deadline = settings
    client = _RangeClient(
        OpenSearchClient(peer, ca, password, deadline=deadline),
        count,
        bundle.documents,
        anchor,
    )
    hashes = {}

    def capture(identifier, _source, content, vectors):
        # Keep the recipe's validator and partition digest intact. The
        # catalog digest also needs the individual hashes in dataset order.
        hashes[identifier] = chunks.digest(
            {"content": content, "content_chunk_vector": vectors}
        )

    with phase_timer.recording() as timings:
        rows, count, digest = projection._inventory(
            client, bundle, index, projected=True, capture=capture
        )
    if _digest(hashes) != digest:
        raise projection.ProjectionError(
            "catalog_projection_inventory_changed"
        )
    return {row["id"] for row in rows.values()}, count, hashes, timings


def _ranges(bundle, workers):
    documents = sorted(bundle.documents, key=lambda row: row["url"])
    page_size = projection.PAGE_SIZE
    size = math.ceil(len(documents) / (workers * page_size)) * page_size
    for start in range(0, len(documents), size):
        selected = tuple(map(_json_wire_copy, documents[start : start + size]))
        yield (
            replace(
                bundle,
                documents=selected,
                by_url={row["url"]: row for row in selected},
                condition_metadata={
                    row["dataset_id"]: _json_wire_copy(
                        bundle.condition_metadata[row["dataset_id"]]
                    )
                    for row in selected
                },
            ),
            documents[start - 1]["url"] if start else None,
        )


def _scan(pool, settings, index, count, ranges):
    jobs = [
        pool.submit(_scan_range, settings, index, count, bundle, anchor)
        for bundle, anchor in ranges
    ]
    native_ids, hashes = set(), {}
    chunks = 0
    for job in as_completed(jobs):
        ids, native_count, native_hashes, timings = job.result()
        phase_timer.include(timings)
        if native_ids & ids or hashes.keys() & native_hashes.keys():
            raise projection.ProjectionError(
                "catalog_projection_inventory_changed"
            )
        native_ids.update(ids)
        hashes.update(native_hashes)
        chunks += native_count
    if len(native_ids) != count or len(hashes) != count:
        raise projection.ProjectionError(
            "catalog_projection_inventory_incomplete"
        )
    return chunks, _digest(hashes)


@contextmanager
def inventory(client, bundle, index):
    """Yield one reader for the two full, independent authority scans."""
    workers = min(MAX_WORKERS, os.cpu_count() or 1)
    if (
        len(bundle.documents) < MIN_PARALLEL_DOCUMENTS
        or workers < 2
        or type(client) is not OpenSearchClient
    ):
        yield None
        return

    settings = client.projection_worker_settings()
    if settings is None:
        yield None
        return
    ranges = tuple(_ranges(bundle, workers))
    process = multiprocessing.get_context("spawn")
    stop = process.Event()
    pool = ProcessPoolExecutor(
        len(ranges),
        mp_context=process,
        initializer=_init_worker,
        initargs=(stop,),
    )
    try:
        yield lambda: _scan(
            pool, settings, index, len(bundle.documents), ranges
        )
    finally:
        stop.set()
        pool.shutdown(cancel_futures=True)
