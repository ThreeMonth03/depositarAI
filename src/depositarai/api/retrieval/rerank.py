"""Share the reranker, its deadlines and session scores across searches."""

import asyncio
import hashlib
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable, Collection, Sequence
from contextlib import nullcontext
from functools import partial
from itertools import cycle
from typing import Any

from depositarai.api.shared.admission import (
    Busy,
    ConcurrencyLimit,
    ScoreCacheSessionKey,
)
from depositarai.api.shared.backend_contract import (
    BackendBusy,
    BackendFailure,
    BackendTimeout,
    before_deadline,
)
from depositarai.api.shared.rerank_replay import passage
from depositarai.api.shared.service_address import RERANKERS, reranker_service
from depositarai.api.shared.session_cache import (
    CacheKey,
    SessionCache,
    has_time_left,
)
from depositarai.api.shared.stages import (
    current_explanation,
    current_trace,
    stage_status,
)
from depositarai.http_server.request_audit import log_diagnostic
from depositarai.reranker.contract import (
    DEVICE,
    LOCK_WAIT_S,
    MODEL_ID,
    MODEL_REVISION,
    REQUEST_DEADLINE_S,
    score_order,
    validate_ranking,
    validate_request,
)

from .languages import ranking_queries
from .ranking import merged_ranking, ranking_calls
from .relevance import relevance_cutoff
from .replay import record_group
from .results import ValidatedSearch
from .search_run import SearchRun

LOGGER = logging.getLogger(__name__)

# Pauses before asking the shared reranker again after it answered busy.
RERANK_BUSY_PAUSES_S = (0.25, 0.5, 1.0)
# Keep time for the reply when a CPU ranking could use the rest of the turn.
AFTER_RANKING_S = 5 if DEVICE == "cpu" else 0


def _record_failure(result: dict[str, Any], error: Exception):
    """Say in the reply and in the log why the index chose the order."""
    if isinstance(error, BackendTimeout):
        warning = "rerank_timeout"
    elif isinstance(error, (Busy, BackendBusy)):
        warning = "rerank_busy"
    else:
        stage_status("rerank", "failed")
        warning = "rerank_unavailable"
    result["warnings"].append(warning)
    log_diagnostic(
        LOGGER,
        "retrieval_degraded",
        result["request_id"],
        stage="rerank",
        kind=type(error).__name__,
    )


def _remaining(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise BackendTimeout("rerank deadline") from None
    return left


async def rank_when_free(
    attempt: Callable[[float], Awaitable[Any]], deadline: float
):
    """Await ``attempt`` again while the shared reranker answers busy.

    The reranker answers busy after waiting ``LOCK_WAIT_S`` for a ranking
    another client runs, such as the other release during a switch. Another
    attempt is sent only while that wait still fits. Other failures are
    never repeated.

    :param attempt: a coroutine function given the seconds left.
    :param deadline: monotonic deadline for all attempts and pauses.
    :return: the first answer that is not busy.
    :raises BackendBusy: when the reranker is still busy.
    """
    left = _remaining(deadline)
    try:
        async with asyncio.timeout(left):
            for pause in (*RERANK_BUSY_PAUSES_S, None):
                try:
                    with before_deadline(deadline):
                        return await attempt(left)
                except BackendBusy:
                    left = _remaining(deadline)
                    if pause is None or left - pause <= LOCK_WAIT_S:
                        raise
                    await asyncio.sleep(pause)
                    left = _remaining(deadline)
                    if left <= LOCK_WAIT_S:
                        raise
    except TimeoutError:
        raise BackendTimeout("rerank deadline") from None


async def _together(work: Callable[[str], Any], copies: Sequence[str]):
    """Let the copies work at the same time. An error cancels the others."""
    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(work(copy)) for copy in copies]
    except ExceptionGroup as errors:  # noqa: F821
        # A bad reply only costs the ranking, so it must not hide a defect.
        _, defects = errors.split((BackendFailure, ValueError, TypeError))
        raise (defects or errors).exceptions[0] from errors
    for task in tasks:
        task.result()  # The group doesn't tell that one was cancelled.


class Reranker:
    """Rank dataset and file passages under the same local admission limit."""

    def __init__(
        self,
        slots: ConcurrencyLimit | None,
        cache: SessionCache,
        copies: int = 1,
        failed: Callable[[str, str], None] = lambda copy, kind: None,
        on_hold: Callable[[str], bool] = lambda copy: False,
    ):
        self.slots = slots
        self.copies = RERANKERS[:copies]
        self._starts = cycle((self.copies, self.copies[::-1]))
        self.failed = failed
        self.on_hold = on_hold
        self.cache = cache
        self.reranker_scores: bool | None = None

    async def _rank(
        self,
        call: Callable[[str, dict[str, Any], float], Awaitable[Any]],
        deadline: float,
        payload: dict[str, Any],
    ):
        value = await rank_when_free(
            lambda left: call("rerank", payload, left), deadline
        )
        _remaining(deadline)
        digests = value.pop("_reranker_digests", None) if value else None
        order, scores = validate_ranking(value, len(payload["passages"]))
        self.reranker_scores = scores is not None
        return order, scores, tuple(digests) if digests else None

    def _check_versions(
        self,
        versions: Collection[tuple[str, ...] | None],
        session: ScoreCacheSessionKey | None,
    ):
        # A missing digest can only agree with another missing one.
        if len(versions) > 1:
            if session is not None:
                self.cache.discard_scores(session)
            raise ValueError("reranker versions disagree")

    async def _rank_group(
        self,
        payload: dict[str, Any],
        rank: Callable[
            [dict[str, Any]],
            Awaitable[
                tuple[
                    Sequence[int],
                    Sequence[float] | None,
                    tuple[str, ...] | None,
                ]
            ],
        ],
        learned: dict[CacheKey, tuple[float, tuple[str, ...] | None]],
        identity: tuple[str, str, str, str] | None,
        reuse: bool,
    ):
        if identity is None:
            order, scores, version = await rank(payload)
            return order, scores, range(len(payload["passages"])), {version}
        # The model scores one passage at a time. The complete input to a
        # score is the exact rank query and projected passage, regardless
        # of the current batch, retrieval order or filter.
        text, passages = validate_request(payload)
        prefix = text.encode() + b"\0"
        keys = [
            (*identity, hashlib.sha256(prefix + value.encode()).digest())
            for value in passages
        ]
        scores, missing, versions = self._cached_scores(keys, reuse)
        if missing:
            order, fresh, version = await rank(
                {"query": text, "passages": [passages[i] for i in missing]}
            )
            versions.add(version)
            if fresh is None:
                if len(missing) == len(keys):
                    return order, None, missing, versions
                raise ValueError("reranker omitted scores for a partial group")
            for i, score in zip(missing, fresh, strict=True):
                learned[keys[i]] = score, version
                scores[i] = score
        return None, scores, missing, versions

    def _cached_scores(self, keys: Sequence[CacheKey], reuse: bool):
        scores: list[Any] = [None] * len(keys)
        versions: set[tuple[str, ...] | None] = set()
        if reuse and self.reranker_scores is True:
            for i, key in enumerate(keys):
                if (hit := self.cache.get("score", key)) is not None:
                    scores[i], version = hit
                    versions.add(version)
        return (
            scores,
            [i for i, score in enumerate(scores) if score is None],
            versions,
        )

    def _available(self, copies: Sequence[str], errors: Collection[str]):
        working = [copy for copy in copies if copy not in errors]
        # A lost call can hold its slot beyond the whole search.
        free = [copy for copy in working if not self.on_hold(copy)]
        return free or working

    async def _share(
        self,
        calls: Sequence[tuple[str, Sequence[int]]],
        ask: Callable[[str, Sequence[int]], Awaitable[None]],
        deadline: float,
    ):
        """Let each copy take the next call until none is left.

        A copy that fails gives its call back and gets no other one, so the
        copy that still works does the rest. Any other error ends the search.
        """
        waiting, errors = deque(calls), dict[str, BackendFailure]()
        copies = next(self._starts)

        async def work(copy: str):
            reranker_service.set(copy)
            while waiting and copy not in errors:
                _remaining(deadline)
                call = waiting.popleft()
                try:
                    await ask(*call)
                except BackendFailure as error:
                    waiting.append(call)
                    errors[copy] = error
                    if len(self.copies) > 1:
                        self.failed(copy, type(error).__name__)

        while waiting:
            working = self._available(copies, errors)
            if len(working) > 1:
                await _together(work, working)
            elif working:
                await work(*working)
            else:
                raise errors[self.copies[0]]

    async def rank_passages(
        self,
        texts: Sequence[str],
        passages: Sequence[str],
        call: Callable[[str, dict[str, Any], float], Awaitable[Any]],
        deadline: float,
        cache_scope: tuple[ScoreCacheSessionKey, str] | None = None,
        record: Callable[
            [
                Sequence[int],
                dict[str, Any],
                Sequence[int],
                Collection[tuple[str, ...] | None],
            ],
            None,
        ]
        | None = None,
    ):
        """Rank passages, each with its own query text.

        All calls share one request deadline, within which a reranker busy
        with another client is asked again (see rank_when_free).

        :param texts: the query text that ranks each passage.
        :param record: a function that is told the input of each call.
        :return: the order and the scores (see merged_ranking).
        :raises Busy, BackendFailure, ValueError, TypeError: if there is no
            ranking. The caller then keeps its own order.
        """
        async with self.slots.claim() if self.slots else nullcontext():
            session = cache_scope[0] if cache_scope else None
            identity = None
            if cache_scope and has_time_left(session):
                identity = (
                    session.key,
                    cache_scope[1],
                    MODEL_ID,
                    MODEL_REVISION,
                )
            ranking_deadline = min(
                time.monotonic() + REQUEST_DEADLINE_S, deadline
            )

            rank = partial(self._rank, call, ranking_deadline)
            reuse = self.reranker_scores is True
            parts = []
            all_versions: set[tuple[str, ...] | None] = set()
            learned: dict[CacheKey, tuple[float, tuple[str, ...] | None]] = {}

            async def ask(text: str, group: Sequence[int]):
                payload = {
                    "query": text,
                    "passages": [passages[i] for i in group],
                }
                order, scores, sent, versions = await self._rank_group(
                    payload,
                    rank,
                    learned,
                    identity,
                    reuse and has_time_left(session),
                )
                if record is not None:
                    record(group, payload, sent, versions)
                all_versions.update(versions)
                self._check_versions(all_versions, session)
                if order is None:
                    assert scores is not None
                    order = score_order(scores)
                parts.append((group, order, scores))

            await self._share(ranking_calls(texts), ask, ranking_deadline)
            _remaining(ranking_deadline)
            ranking = merged_ranking(parts, len(passages))
            self.cache.put("score", session, learned)
            return ranking

    async def rerank_candidates(
        self,
        run: SearchRun,
        found: ValidatedSearch,
        session: ScoreCacheSessionKey | None,
        message_words: str = "",
    ):
        """Rerank verified candidates, retaining their order on failure.

        Rows ranked with different query texts (see ranking_queries) are
        merged by score. The relevance band uses the best score across all
        groups before truncation. An older reranker leaves relevance
        unknown.
        """
        if not found.rows:
            return found
        result = run.result
        stage_status("rerank", "unmeasured")
        result["rerank_status"] = "fallback"
        capture = result["_rerank_capture"]
        clock = time.monotonic()
        try:
            texts = ranking_queries(run.request, found.rows, message_words)
            explanation = current_explanation()
            if explanation is not None:
                for row, text in zip(found.rows, texts, strict=True):
                    if row["dataset_id"] == explanation.dataset_id:
                        explanation.ranking_text = text
                        break
            order, scores = await self.rank_passages(
                texts,
                [passage(row) for row in found.rows],
                run.call,
                run.deadline - AFTER_RANKING_S,
                (session, run.settings.manifest_sha256) if session else None,
                capture and partial(record_group, capture, found.rows),
            )
            result["timing_ms"]["rerank"] = round(
                (time.monotonic() - clock) * 1000, 3
            )
            if scores is not None:
                cutoff = relevance_cutoff(max(scores))
                result["_scores"] = {
                    found.rows[i]["dataset_id"]: score
                    for i, score in enumerate(scores)
                }
                result["_relevant"] = {
                    found.rows[i]["dataset_id"]
                    for i, score in enumerate(scores)
                    if score >= cutoff
                }
                result["rerank_relevance_cutoff"] = cutoff
            found = ValidatedSearch(tuple(found.rows[i] for i in order))
            result.update(ranking="nvidia-rerank", rerank_status="applied")
            stage_status("rerank", "executed")
        except (Busy, BackendFailure, ValueError, TypeError) as error:
            _record_failure(result, error)
        if (trace := current_trace.get()) is not None:
            trace.ranked(found.rows, result.get("_scores", {}))
        return found
