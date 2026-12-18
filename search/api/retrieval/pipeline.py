"""Shared lexical/vector retrieval and reciprocal rank fusion."""

import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
from math import ceil
from threading import BoundedSemaphore

from ..shared.backend import (
    MAX_WORKER_THREADS,
    RETRIEVAL_TIMEOUT_S,
    observe_stage,
)
from ..shared.backend_contract import (
    BackendBusy,
    BackendTimeout,
    CallDeadline,
    current_deadline,
)
from ..shared.stages import current_trace, stage_status

LOGGER = logging.getLogger(__name__)
BRANCHES = ("lexical", "vector")
_RRF_K = 61  # The RRF constant 60 plus one for zero-based ranks.
# Leave deadline headroom for required recall and fusion.
_VECTOR_BUDGET_S = 11
# At most one optional arm per adapter thread. A timed-out exchange keeps
# its slot until it exits, preventing a queue of abandoned work.
_vector_slots = BoundedSemaphore(MAX_WORKER_THREADS)
_vector_workers = ThreadPoolExecutor(
    max_workers=MAX_WORKER_THREADS, thread_name_prefix="search-vector"
)


def retrieve_with_embedding(client, queries, conditions, top_k):
    """Retrieve keyword hits and fuse any vector hits within their budget."""
    deadline = current_deadline.get() or CallDeadline(RETRIEVAL_TIMEOUT_S)
    return deadline.run(
        _retrieve_with_embedding, client, queries, conditions, top_k, deadline
    )


def _retrieve_with_embedding(client, queries, conditions, top_k, deadline):
    vector_deadline = CallDeadline(
        min(_VECTOR_BUDGET_S, deadline.remaining() / 2)
    )
    with deadline.on_cancel(vector_deadline.cancel):
        vector = _start_vector(client, queries, conditions, vector_deadline)
        try:
            lexical = _lexical_recall(client, queries, conditions)
            vector_hits = _vector_result(vector, vector_deadline)
        finally:
            vector_deadline.cancel()
            if vector is not None:
                vector.cancel()
    deadline.remaining()
    if vector_hits is None:
        LOGGER.warning("retrieval_degraded stage=vector fallback=keyword")
        if (trace := current_trace.get()) is not None:
            trace.recall_failed("vector")
    fused, found = _fuse_recall(
        client, queries, conditions, lexical, vector_hits, top_k
    )
    return fused, found, vector_hits is None


def _start_vector(client, queries, conditions, deadline):
    slots = _vector_slots
    if not slots.acquire(blocking=False):
        return None
    try:
        future = _vector_workers.submit(
            copy_context().run,
            _optional_vector,
            client,
            queries,
            conditions,
            deadline,
        )
    except BaseException:
        slots.release()
        raise
    future.add_done_callback(lambda _future: slots.release())
    return future


def _optional_vector(client, queries, conditions, deadline):
    try:
        vectors = deadline.run(_embed, client, queries)
        return deadline.run(
            _vector_recall, client, queries, conditions, vectors
        )
    except Exception:  # noqa: BLE001
        # Any optional vector failure falls back to keyword recall.
        return None


def _vector_result(future, deadline):
    if future is None:
        return None
    try:
        return future.result(timeout=max(0, deadline.seconds_left()))
    except TimeoutError:
        return None


@contextmanager
def _observe_recall(stage):
    stage_status(stage, "unmeasured")
    try:
        yield
    except (BackendTimeout, TimeoutError, BackendBusy):
        raise
    except Exception:
        trace = current_trace.get()
        if trace is not None:
            trace.recall_failed(stage)
        raise


def _embed(client, queries):
    with _observe_recall("vector"):
        return client.embed(queries)


def _lexical_recall(client, queries, conditions):
    return {
        query: _retrieve_hits(
            client, query, conditions, "lexical", None, form, len(queries)
        )
        for form, query in enumerate(queries)
    }


def _vector_recall(client, queries, conditions, vectors):
    return {
        query: _retrieve_hits(
            client, query, conditions, "vector", vector, form, len(queries)
        )
        for form, (query, vector) in enumerate(
            zip(queries, vectors, strict=True)
        )
    }


def _retrieve_hits(client, query, conditions, branch, vector, form, count):
    deadline = current_deadline.get()
    if deadline is not None:
        deadline.remaining()
    stage = "bm25" if branch == "lexical" else "vector"
    with _observe_recall(stage):
        hits = client.retrieve(query, conditions, branch, vector)
        if deadline is not None:
            deadline.remaining()
    trace = current_trace.get()
    if trace is not None:
        trace.recalled(stage, form, hits, count)
    return hits


@dataclass(frozen=True, slots=True)
class _RankedHit:
    id: str
    score: float


def _reciprocal_rank_fusion(
    rankings: list[list[tuple[str, float]]], top_k: int | None
) -> list[_RankedHit]:
    if top_k is not None and top_k <= 0:
        raise ValueError("top_k must be greater than 0.")
    if not rankings:
        return []

    count = len(rankings)
    # Retain the original floating-point operations, including empty lists.
    weight = (1 / count) * count
    scale = count / _RRF_K
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, (identifier, _) in enumerate(ranking):
            scores[identifier] = scores.get(identifier, 0) + weight / (
                _RRF_K + rank
            )

    # Every occurrence contributes. Stable sorting keeps first-seen ties.
    hits = [_RankedHit(key, score / scale) for key, score in scores.items()]
    return sorted(hits, key=lambda hit: hit.score, reverse=True)[:top_k]


def _fuse(rankings, top_k, area_ids, *, reserve_unknown=False, exact_ids=()):
    preserve = area_ids or exact_ids
    ranked = _reciprocal_rank_fusion(rankings, None if preserve else top_k)
    if not preserve:
        return ranked

    reserved = set([hit.id for hit in ranked if hit.id in exact_ids][:top_k])
    if area_ids:
        reserve = min(10, ceil(top_k / 4))
        inside = [hit.id for hit in ranked if hit.id in area_ids]
        reserved.update(inside[: min(reserve, top_k - len(reserved))])
        if reserve_unknown and top_k > 1:
            outside = [hit.id for hit in ranked if hit.id not in area_ids]
            reserved.update(outside[: min(reserve, top_k - len(reserved))])
    remaining = [hit.id for hit in ranked if hit.id not in reserved]
    selected = reserved.union(remaining[: top_k - len(reserved)])
    return [hit for hit in ranked if hit.id in selected]


def _fuse_recall(client, queries, conditions, lexical, vector, top_k):
    # Keep the same tie order when both branches succeed. Failed vector
    # recall contributes no partial rankings, including earlier query forms.
    rankings, found = [], {branch: [] for branch in BRANCHES}
    for query in queries:
        for branch, source in (("lexical", lexical), ("vector", vector)):
            if source is None:
                continue
            hits = source[query]
            found[branch].extend(identifier for identifier, _ in hits)
            rankings.append(hits)
    if getattr(client, "exact_urls", ()):
        exact = client.exact_recall(queries[0], conditions)
        if exact:
            found["exact"] = [identifier for identifier, _ in exact]
            rankings.append(exact)
    with observe_stage("rrf"):
        fused = _fuse(
            rankings,
            top_k,
            getattr(client, "area_ids", None),
            reserve_unknown=getattr(client, "map_area", False),
            exact_ids=found.get("exact", ()),
        )
    trace = current_trace.get()
    if trace is not None:
        trace.fused(fused)
    return fused, found


def retrieve(client, queries, conditions, vectors, top_k):
    """Fuse required keyword and precomputed vector recall."""
    return _fuse_recall(
        client,
        queries,
        conditions,
        _lexical_recall(client, queries, conditions),
        _vector_recall(client, queries, conditions, vectors),
        top_k,
    )
