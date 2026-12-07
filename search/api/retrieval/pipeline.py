"""Shared lexical/vector retrieval with the pinned upstream RRF component."""

from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from threading import Lock

from haystack import Document
from haystack.components.joiners import DocumentJoiner

from ..shared.backend import (
    RETRIEVAL_TIMEOUT_S,
    BackendTimeout,
    CallDeadline,
    LocalBackend,
    current_deadline,
)

BRANCHES = ("lexical", "vector")
# One extra CPU worker per API process. Busy searches keep the serial path
# without waiting for this slot or changing their request admission.
_overlap_slot = Lock()
_embedding_worker = ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="search-embed"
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
            client, queries, conditions, client.embed(queries), top_k
        )
    vectors, lexical = _overlapped_recall(
        client, queries, conditions, deadline, slot
    )
    return retrieve(
        client, queries, conditions, vectors, top_k, lexical=lexical
    )


def _lexical_recall(client, queries, conditions):
    return {
        query: _retrieve_hits(client, query, conditions, "lexical", None)
        for query in queries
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
                deadline.stopped.set()
            raise

    try:
        deadline.remaining()
        futures.append(_embedding_worker.submit(branch, client.embed, queries))
        # Only embedding adds a worker. Keyword work uses the existing pool
        # so the adapter can return the first failure while either drains.
        futures.append(
            LocalBackend._executor.submit(
                branch, _lexical_recall, client, queries, conditions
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
        deadline.stopped.set()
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


def _retrieve_hits(client, query, conditions, branch, vector):
    deadline = current_deadline.get()
    if deadline is not None:
        deadline.remaining()
    return client.retrieve(query, conditions, branch, vector)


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
    for query, vector in zip(queries, vectors, strict=True):
        for branch in BRANCHES:
            hits = (
                lexical[query]
                if branch == "lexical" and lexical is not None
                else _retrieve_hits(client, query, conditions, branch, vector)
            )
            found[branch].extend(identifier for identifier, _ in hits)
            rankings.append(
                [
                    Document(id=identifier, score=score)
                    for identifier, score in hits
                ]
            )
    fusion = DocumentJoiner(join_mode="reciprocal_rank_fusion", top_k=top_k)
    return fusion.run(documents=rankings)["documents"], found
