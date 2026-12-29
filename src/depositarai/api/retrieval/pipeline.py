"""Shared lexical/vector retrieval and reciprocal rank fusion."""

from collections.abc import Mapping, Sequence
from concurrent.futures import Future
from typing import TYPE_CHECKING, Any

from depositarai.api.shared.stages import DatasetSearchExplanation, StageName
from depositarai.http_server.request_audit import log_diagnostic

if TYPE_CHECKING:
    from .index import IndexClient

import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
from math import ceil
from threading import BoundedSemaphore

from depositarai.api.shared.backend import (
    MAX_WORKER_THREADS,
    RETRIEVAL_TIMEOUT_S,
    observe_stage,
)
from depositarai.api.shared.backend_contract import (
    BackendBusy,
    BackendTimeout,
    CallDeadline,
    current_deadline,
)
from depositarai.api.shared.stages import (
    current_explanation,
    current_trace,
    stage_status,
)
from depositarai.catalog.query import AREA_RESERVE

LOGGER = logging.getLogger(__name__)
HitsByQuery = Mapping[str, list[tuple[str, float]]]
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


def retrieve_with_embedding(
    client: "IndexClient",
    queries: Sequence[str],
    conditions: Mapping[str, Any],
    top_k: int,
    *,
    probe: bool = False,
):
    """Retrieve keyword hits and fuse any vector hits within their budget."""
    deadline = current_deadline.get() or CallDeadline(RETRIEVAL_TIMEOUT_S)
    return deadline.run(
        _retrieve_with_embedding,
        client,
        queries,
        conditions,
        top_k,
        deadline,
        probe,
    )


def _retrieve_with_embedding(
    client: "IndexClient",
    queries: Sequence[str],
    conditions: Mapping[str, Any],
    top_k: int,
    deadline: CallDeadline,
    probe: bool,
):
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
    # Every eligible keyword hit has a vector. An empty branch is then a
    # failed recall, even if the index reported success. Only a probe with
    # a sparse filter accepts it.
    if (
        not probe
        and vector_hits is not None
        and any(lexical.values())
        and not any(vector_hits.values())
    ):
        vector_hits = None
    if vector_hits is None:
        log_diagnostic(
            LOGGER, "retrieval_degraded", stage="vector", fallback="keyword"
        )
        if (trace := current_trace.get()) is not None:
            trace.recall_failed("vector")
    fused, found = _fuse_recall(
        client, queries, conditions, lexical, vector_hits, top_k
    )
    return fused, found, vector_hits is None


def _start_vector(
    client: "IndexClient",
    queries: Sequence[str],
    conditions: Mapping[str, Any],
    deadline: CallDeadline,
):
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


def _optional_vector(
    client: "IndexClient",
    queries: Sequence[str],
    conditions: Mapping[str, Any],
    deadline: CallDeadline,
):
    try:
        vectors = deadline.run(_embed, client, queries)
        return deadline.run(
            _vector_recall, client, queries, conditions, vectors
        )
    except Exception:  # noqa: BLE001
        # Any optional vector failure falls back to keyword recall.
        return None


def _vector_result(
    future: Future[HitsByQuery | None] | None, deadline: CallDeadline
):
    if future is None:
        return None
    try:
        return future.result(timeout=max(0, deadline.seconds_left()))
    except TimeoutError:
        return None


@contextmanager
def _observe_recall(stage: StageName):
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


def _embed(client: "IndexClient", queries: Sequence[str]):
    with _observe_recall("vector"):
        return client.embed(queries)


def _lexical_recall(
    client: "IndexClient",
    queries: Sequence[str],
    conditions: Mapping[str, Any],
):
    return {
        query: _retrieve_hits(
            client, query, conditions, "lexical", None, form, len(queries)
        )
        for form, query in enumerate(queries)
    }


def _vector_recall(
    client: "IndexClient",
    queries: Sequence[str],
    conditions: Mapping[str, Any],
    vectors: Sequence[list[float]],
):
    return {
        query: _retrieve_hits(
            client, query, conditions, "vector", vector, form, len(queries)
        )
        for form, (query, vector) in enumerate(
            zip(queries, vectors, strict=True)
        )
    }


def _retrieve_hits(
    client: "IndexClient",
    query: str,
    conditions: Mapping[str, Any],
    branch: str,
    vector: list[float] | None,
    form: int,
    count: int,
):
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
    rankings: list[list[tuple[str, float]]],
) -> list[_RankedHit]:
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
    return sorted(hits, key=lambda hit: hit.score, reverse=True)


def _fuse(
    rankings: list[list[tuple[str, float]]],
    top_k: int,
    area_ids: frozenset[str] | None,
    *,
    reserve_unknown: bool = False,
    exact_ids: Sequence[str] = (),
    explanation: DatasetSearchExplanation | None = None,
):
    ranked = _reciprocal_rank_fusion(rankings)
    if explanation:
        explanation.fusion_rank = next(
            (
                i
                for i, hit in enumerate(ranked, 1)
                if hit.id == explanation.dataset_id
            ),
            None,
        )
    if len(ranked) <= top_k:
        return ranked

    reserved = set([hit.id for hit in ranked if hit.id in exact_ids][:top_k])
    if area_ids:
        reserve = min(AREA_RESERVE, ceil(top_k / 4))
        inside = [hit.id for hit in ranked if hit.id in area_ids]
        reserved.update(inside[: min(reserve, top_k - len(reserved))])
        if reserve_unknown and top_k > 1:
            outside = [hit.id for hit in ranked if hit.id not in area_ids]
            reserved.update(outside[: min(reserve, top_k - len(reserved))])
    # Repeated translations can outvote even the original first hit.
    # A shared leader needs only one slot. Fill and emit in fused order.
    for ranking in rankings:
        if len(reserved) == top_k:
            break
        if ranking:
            reserved.add(ranking[0][0])
    remaining = [hit.id for hit in ranked if hit.id not in reserved]
    selected = reserved.union(remaining[: top_k - len(reserved)])
    return [hit for hit in ranked if hit.id in selected]


def _fuse_recall(
    client: "IndexClient",
    queries: Sequence[str],
    conditions: Mapping[str, Any],
    lexical: HitsByQuery,
    vector: HitsByQuery | None,
    top_k: int,
):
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
    trace = current_trace.get()
    with observe_stage("rrf"):
        fused = _fuse(
            rankings,
            top_k,
            getattr(client, "area_ids", None),
            reserve_unknown=getattr(client, "map_area", False),
            exact_ids=found.get("exact", ()),
            explanation=current_explanation(),
        )
    if trace is not None:
        trace.fused(fused)
        if (explanation := trace.explanation) is not None:
            explanation.recall_limit = top_k
            explanation.vector_used = vector is not None
            explanation.exact = explanation.dataset_id in found.get(
                "exact", ()
            )
    return fused, found
