"""Shared lexical/vector retrieval with the pinned upstream RRF component."""

from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import copy_context
from math import ceil
from threading import Lock

from haystack import Document
from haystack.components.joiners import DocumentJoiner

from ..shared.backend import (
    RETRIEVAL_TIMEOUT_S,
    BackendBusy,
    BackendTimeout,
    CallDeadline,
    current_deadline,
    observe_stage,
)

from ..shared.stages import current_trace, stage_status

BRANCHES = ("lexical", "vector")
# One extra CPU worker per API process. Busy searches keep the serial path
# without waiting for this slot or changing their request admission.
_overlap_slot = Lock()
_embedding_worker = ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="search-embed"
)
_lexical_worker = ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="search-lexical"
)


def retrieve_with_embedding(client, queries, conditions, top_k):
    """Run keyword searches while one CPU request embeds the same texts."""
    deadline = current_deadline.get() or CallDeadline(RETRIEVAL_TIMEOUT_S)
    return deadline.run(
        _retrieve_with_embedding, client, queries, conditions, top_k, deadline
    )


def _retrieve_with_embedding(client, queries, conditions, top_k, deadline):
    slot = _overlap_slot
    if not slot.acquire(blocking=False):
        return retrieve(
            client, queries, conditions, _embed(client, queries), top_k
        )
    vectors, lexical = _overlapped_recall(
        client, queries, conditions, deadline, slot
    )
    return retrieve(
        client, queries, conditions, vectors, top_k, lexical=lexical
    )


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


def _overlapped_recall(client, queries, conditions, deadline, slot):
    futures, failures = [], []
    failure_lock = Lock()

    def branch(operation, *args):
        try:
            return deadline.run(operation, *args)
        except Exception as error:
            with failure_lock:
                failures.append(error)
                deadline.cancel()
            raise

    try:
        deadline.remaining()
        futures.append(
            _embedding_worker.submit(
                copy_context().run, branch, _embed, client, queries
            )
        )
        # The caller itself occupies a worker. The lexical branch must
        # progress even when every adapter worker is waiting for a model.
        futures.append(
            _lexical_worker.submit(
                copy_context().run,
                branch,
                _lexical_recall,
                client,
                queries,
                conditions,
            )
        )
        _, pending = wait(
            futures,
            timeout=deadline.seconds_left(),
            return_when=FIRST_EXCEPTION,
        )
        if failures:
            raise failures[0]
        if pending:
            raise BackendTimeout("retrieval deadline exceeded")
        deadline.remaining()
        return tuple(future.result() for future in futures)
    except Exception:
        deadline.cancel()
        raise
    finally:
        _finish_overlap(futures, slot)


def _finish_overlap(futures, slot):
    """Release the extra work slot only after both CPU branches finish."""
    if not futures:
        slot.release()
        return
    pending = len(futures)
    lock = Lock()

    def finished(_future):
        nonlocal pending
        with lock:
            pending -= 1
            if not pending:
                slot.release()

    for future in futures:
        future.cancel()
        future.add_done_callback(finished)


def _retrieve_hits(client, query, conditions, branch, vector, form, count):
    deadline = current_deadline.get()
    if deadline is not None:
        deadline.remaining()
    stage = "bm25" if branch == "lexical" else "vector"
    with _observe_recall(stage):
        hits = client.retrieve(query, conditions, branch, vector)
    trace = current_trace.get()
    if trace is not None:
        trace.recalled(stage, form, hits, count)
    return hits


def _fuse(rankings, top_k, area_ids, *, reserve_unknown=False):
    fusion = DocumentJoiner(
        join_mode="reciprocal_rank_fusion", top_k=None if area_ids else top_k
    )
    ranked = fusion.run(documents=rankings)["documents"]
    if not area_ids:
        return ranked

    reserve = min(10, ceil(top_k / 4))
    in_area = [hit.id for hit in ranked if hit.id in area_ids]
    reserved = set(in_area[:reserve])
    if reserve_unknown and top_k > 1:
        unknown = [hit.id for hit in ranked if hit.id not in area_ids]
        reserved.update(unknown[: max(1, reserve)])
    remaining = [hit.id for hit in ranked if hit.id not in reserved]
    selected = reserved.union(remaining[: top_k - len(reserved)])
    return [hit for hit in ranked if hit.id in selected]


def retrieve(client, queries, conditions, vectors, top_k, *, lexical=None):
    """Search both branches with each query text and fuse every ranking.

    Reciprocal rank fusion weighs each ranking equally, taken in a fixed
    order: each text's lexical, then vector hits. A failing branch fails
    the search rather than returning one-sided results.

    :param queries: the query, then the other forms it also retrieves with.
    :param vectors: the embedding of each query text, in the same order.
    :param lexical: checked keyword hits already retrieved, when available.
    :return: the fused documents, best first, and the IDs each branch found
        with any text.
    """
    rankings, found = [], {branch: [] for branch in BRANCHES}
    for form, (query, vector) in enumerate(zip(queries, vectors, strict=True)):
        for branch in BRANCHES:
            hits = (
                lexical[query]
                if branch == "lexical" and lexical is not None
                else _retrieve_hits(
                    client,
                    query,
                    conditions,
                    branch,
                    vector,
                    form,
                    len(queries),
                )
            )
            found[branch].extend(identifier for identifier, _ in hits)
            rankings.append(
                [
                    Document(id=identifier, score=score)
                    for identifier, score in hits
                ]
            )
    with observe_stage("rrf"):
        fused = _fuse(
            rankings,
            top_k,
            getattr(client, "area_ids", None),
            reserve_unknown=getattr(client, "map_area", False),
        )
    trace = current_trace.get()
    if trace is not None:
        trace.fused(fused)
    return fused, found
