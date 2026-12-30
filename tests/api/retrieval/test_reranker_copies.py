"""Two copies of the reranker against one, on a simulated clock."""

import asyncio
import json
import time
from collections import Counter
from functools import partial
from math import ceil
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from depositarai.api import backend_operations
from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.replay import record_group, start_capture
from depositarai.api.retrieval.rerank import Reranker
from depositarai.api.retrieval.retrieval_backend import RetrievalBackend
from depositarai.api.shared import model_slots
from depositarai.api.shared.admission import Busy, ScoreCacheSessionKey
from depositarai.api.shared.backend_contract import (
    BackendBusy,
    BackendFailure,
    BackendTimeout,
    CallDeadline,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.service_address import RERANKERS, reranker_service
from depositarai.reranker.contract import (
    DEADLINE_HEADER,
    MODEL_DIGEST_HEADER,
    PROMPT_DIGEST_HEADER,
    rank_scores,
)
from depositarai.transport.http import HTTPResponse
from tests.support.dataset_fixtures import (
    ConversationFixture,
    ranked_with_digests,
)
from tests.support.simulated_loop import simulate

BATCH_SECONDS = 0.5
FIRST, SECOND = RERANKERS


def engine(copies=2):
    config = Settings(
        "development",
        "b" * 64,
        Path("catalog"),
        Path("key"),
        rerank_enabled=True,
        reranker_copies=copies,
    )
    backend = RetrievalBackend(
        settings=config, turn_slots=2, scope_slots=1, answer_slots=1
    )
    return RetrievalEngine(backend, config)


def cache_scope():
    ends = int(time.time() * 1000) + 60000
    return ScoreCacheSessionKey("a" * 64, ends), "catalog"


class Copies:
    """The model scores a passage with its number, four at a time."""

    def __init__(self, count=2, **faults):
        self.ranker = engine(count).reranker
        self.failed = []
        self.ranker.failed = lambda *what: self.failed.append(what)
        # What a copy does at the end of a call, instead of its reply.
        self.faults = faults
        self.cleanup_error = None
        self.busy = {name: asyncio.Lock() for name in RERANKERS}
        self.sent, self.stopped = [], []

    async def call(self, operation, payload, timeout):
        assert operation == "rerank" and timeout > 0
        name, passages = reranker_service.get(), payload["passages"]
        self.sent.append((payload["query"], *passages))
        try:
            async with self.busy[name]:
                await asyncio.sleep(ceil(len(passages) / 4) * BATCH_SECONDS)
                if fault := self.faults.get(name):
                    return await fault()
        except asyncio.CancelledError:
            self.stopped.append((name, time.monotonic()))
            if self.cleanup_error:
                raise self.cleanup_error from None
            raise
        return ranked_with_digests([float(text) for text in passages])

    async def rank(self, texts, **options):
        passages = list(map(str, range(len(texts))))
        return await self.ranker.rank_passages(
            texts, passages, self.call, 8, **options
        )

    def error(self, texts, **options):
        """Return what ended the search, and after how many seconds."""

        async def search():
            ranking = self.rank(texts, **options)
            [error] = await asyncio.gather(ranking, return_exceptions=True)
            return error

        return simulate(search())


def fails(error, after=0.0):
    async def fault():
        await asyncio.sleep(after)
        raise error

    return fault


def replies(scores, digest="a"):
    async def fault():
        return ranked_with_digests(scores, digest * 64)

    return fault


@settings(deadline=None)
@example(["water"] * 21)  # A short call ends long before a full one.
@example(["water"] * 40)
@given(st.lists(st.sampled_from(["水", "water"]), min_size=1, max_size=40))
def test_two_healthy_copies_get_the_same_calls_as_one(texts):
    one, two = Copies(1), Copies()
    expected, alone = simulate(one.rank(texts))
    found, together = simulate(two.rank(texts))
    assert found == expected
    assert Counter(two.sent) == Counter(one.sent)
    assert not two.failed
    assert together <= alone
    if texts == ["water"] * 40:
        assert (alone, together) == (5, 2.5)


@pytest.mark.parametrize("ill", RERANKERS)
@pytest.mark.parametrize("error", [BackendFailure, BackendTimeout])
@pytest.mark.parametrize("after", [0, 0.5])
def test_the_other_copy_does_what_one_leaves(ill, error, after):
    """It does so even after it has finished its own part."""
    texts = ["water"] * 40
    rows = [{"dataset_id": str(i)} for i in range(40)]
    copies = Copies(**{ill: fails(error(), after)})
    capture = start_capture()
    options = {
        "cache_scope": cache_scope(),
        "record": partial(record_group, capture, rows),
    }
    found, spent = simulate(copies.rank(texts, **options))
    assert found == simulate(Copies(1).rank(texts))[0]
    assert spent == 5 + after
    assert copies.failed == [(ill, error.__name__)]
    assert len(capture["calls"]) == 2
    ranked = Counter(row["dataset_id"] for row in capture["inputs"])
    assert ranked == Counter(row["dataset_id"] for row in rows)
    copies.sent.clear()
    assert simulate(copies.rank(texts, **options))[0] == found
    assert not copies.sent, "the scores were not kept"


@pytest.mark.parametrize("ill", RERANKERS)
def test_a_copy_that_hangs_costs_the_ranking(ill):
    copies = Copies(**{ill: fails(BackendFailure(), 3600)})
    error, spent = copies.error(["water"] * 40)
    assert (type(error), spent) == (BackendTimeout, 8)
    assert copies.failed == [(ill, "BackendTimeout")]
    assert len(copies.sent) == 2


def test_two_visitors_get_no_call_twice():
    copies = Copies()

    async def visitors():
        ranked = asyncio.gather(*(copies.rank([q] * 40) for q in "ab"))
        return await ranked

    found, spent = simulate(visitors())
    assert found[0] == found[1]
    assert len(copies.sent) == len(set(copies.sent)) == 4
    assert spent == 5
    assert not copies.failed


@pytest.mark.parametrize("delays", [(0, 1), (1, 0)])
def test_the_error_of_the_first_copy_counts(delays):
    """The visitor reads the same as with this copy alone."""
    errors = BackendTimeout("first"), BackendBusy("second")
    faults = dict(zip(RERANKERS, map(fails, errors, delays), strict=True))
    copies = Copies(**faults)
    error, _ = copies.error(["water"] * 40)
    assert error is errors[0]
    assert {copy for copy, _ in copies.failed} == {*RERANKERS}
    copies = Copies(1, **faults)
    assert copies.error(["water"] * 40)[0] is error
    assert not copies.failed


@pytest.mark.parametrize("count", [1, 2])
def test_versions_are_checked_as_each_group_ends(count):
    """An old score must not outlive the change of the reranker."""
    copies = Copies(count, **{SECOND: fails(BackendFailure())})
    scope = cache_scope()
    simulate(copies.rank(["water"], cache_scope=scope))
    kept = copies.ranker.cache.kinds["score"]
    assert kept
    copies.sent.clear()
    copies.faults[FIRST] = replies([1.0] * (20 if count == 1 else 1), "b")
    copies.faults[SECOND] = replies([1.0] * 20, "b")
    texts = ["water"] + ["水"] * 21
    error, _ = copies.error(texts, cache_scope=scope)
    assert type(error) is ValueError
    assert "versions disagree" in str(error)
    assert len(copies.sent) == count
    assert not kept


def test_scores_of_two_versions_never_mix():
    copies = Copies(**{SECOND: replies([1.0] * 20, "b")})
    error, _ = copies.error(["water"] * 40, cache_scope=cache_scope())
    assert type(error) is ValueError
    assert "versions disagree" in str(error)
    assert not copies.ranker.cache.kinds["score"]


def refuse(*_):
    raise KeyError("ours")


@pytest.mark.parametrize(
    ("fault", "options", "expected"),
    [
        (replies([1.0, 2.0]), {}, ValueError),
        (fails(RuntimeError("ours")), {}, RuntimeError),
        (fails(BackendFailure()), {}, KeyError),
        (None, {"record": refuse}, KeyError),
        (fails(asyncio.CancelledError()), {}, asyncio.CancelledError),
    ],
)
def test_any_other_error_ends_the_search_at_once(fault, options, expected):
    """The first copy still ranks its 20 passages, the second has one."""
    copies = Copies(**{SECOND: fault})
    copies.ranker.failed = refuse
    error, spent = copies.error(["water"] * 21, **options)
    assert type(error) is expected
    if expected is not asyncio.CancelledError:
        assert spent == BATCH_SECONDS
        assert copies.stopped == [(FIRST, BATCH_SECONDS)]


def test_a_bad_reply_does_not_hide_a_defect():
    copies = Copies(**{SECOND: replies([1.0, 2.0])})
    copies.cleanup_error = RuntimeError("ours")
    assert copies.error(["water"] * 21)[0] is copies.cleanup_error


def test_two_bad_replies_at_once_only_cost_the_ranking():
    copies = Copies(**dict.fromkeys(RERANKERS, replies([1.0])))
    assert type(copies.error(["water"] * 40)[0]) is ValueError


def test_a_search_that_is_given_up_stops_both_copies():
    copies = Copies()

    async def give_up():
        search = asyncio.create_task(copies.rank(["water"] * 40))
        await asyncio.sleep(1)
        search.cancel()
        await asyncio.wait([search])
        assert search.cancelled()

    _, spent = simulate(give_up())
    assert spent == 1
    assert sorted(copies.stopped) == [(FIRST, 1), (SECOND, 1)]


def test_each_copy_has_its_own_address_and_turn(monkeypatch, caplog):
    """A lost call of one copy doesn't hold the other one up."""
    search = engine()
    slots = search.backend.model_slots
    asked = []
    first_slot_active = []

    def send(request, **_):
        asked.append(request.url)
        first_slot_active.append(bool(slots._slots["rerank"]._active))
        if "reranker-2" not in request.url:
            raise ConnectionRefusedError
        # The first copy may still work, so only its own turn stays taken.
        assert not slots._slots["rerank"]._active
        slots._slots["rerank"]._held_until.append(float("inf"))
        scores = [1] * len(json.loads(request.body)["passages"])
        body = json.dumps(rank_scores(scores)).encode()
        return HTTPResponse(200, (), body, request.url)

    monkeypatch.setattr(
        backend_operations,
        "service_address",
        lambda name, port: f"http://{name}:{port}",
    )
    monkeypatch.setattr(
        model_slots,
        "UrllibTransport",
        lambda **_: SimpleNamespace(send=send),
    )
    found, _ = simulate(
        search.reranker.rank_passages(
            ["water"] * 40, ["text"] * 40, search.backend.call, float("inf")
        )
    )
    assert found == ([*range(40)], [1] * 40)
    first, second = (f"http://{name}:8001/rerank" for name in RERANKERS)
    assert Counter(asked) == {first: 1, second: 2}
    assert first_slot_active == [True, False, False]
    assert (
        'depositar_reranker_copy_failed_total{copy="reranker"} 1\n'
        in slots.metrics()
    )
    [line] = [json.loads(record.message) for record in caplog.records]
    assert (line["event"], line["copy"]) == (
        "reranker_copy_failed",
        "reranker",
    )


def slot_search(monkeypatch, lost=()):
    search = engine()
    asked = []

    def transport(*, on_connect):
        def send(request, **_):
            copy = reranker_service.get()
            asked.append(copy)
            on_connect(Mock())
            if copy in lost:
                raise ConnectionResetError
            scores = [1] * len(json.loads(request.body)["passages"])
            body = json.dumps(rank_scores(scores)).encode()
            return HTTPResponse(200, (), body, request.url)

        return SimpleNamespace(send=send)

    monkeypatch.setattr(model_slots, "UrllibTransport", transport)
    monkeypatch.setattr(
        backend_operations, "service_address", lambda name, port: name
    )

    # The simulated executor runs inline. Advance its clock on a slot wait.
    def wait(seconds):
        asyncio.get_running_loop().now += seconds

    monkeypatch.setattr(model_slots.Condition, "wait", lambda _, s: wait(s))
    return search, asked


def test_a_lost_call_leaves_the_other_copy_free(monkeypatch):
    search, asked = slot_search(monkeypatch, [FIRST])

    async def rank(count):
        return await search.reranker.rank_passages(
            ["water"] * count, ["text"] * count, search.backend.call, 8
        )

    async def visits():
        await rank(1)
        return await rank(40)

    assert simulate(visits())[0] == ([*range(40)], [1] * 40)
    assert asked == [FIRST, SECOND, SECOND, SECOND]
    assert (
        'depositar_model_unconfirmed_total{role="rerank"} 1'
        in search.backend.model_slots.metrics()
    )


def test_two_held_copies_still_wait(monkeypatch):
    search, asked = slot_search(monkeypatch, RERANKERS)

    async def visits():
        for error in (BackendFailure, BackendTimeout):
            with pytest.raises(error):
                await search.reranker.rank_passages(
                    ["water"], ["text"], search.backend.call, 8
                )

    _, spent = simulate(visits())
    assert spent == 8
    assert asked == [FIRST, SECOND]


def test_one_part_alternates_between_copies(monkeypatch):
    search, asked = slot_search(monkeypatch)

    async def visits():
        for _ in range(10):
            await search.reranker.rank_passages(
                ["water"], ["text"], search.backend.call, 8
            )

    simulate(visits())
    assert asked == [FIRST, SECOND] * 5


def test_only_the_turns_starting_at_the_hung_copy_time_out(monkeypatch):
    search, asked = slot_search(monkeypatch)
    slot = search.backend.model_slots._slots["rerank"]

    async def call(operation, payload, timeout):
        if reranker_service.get() == FIRST:
            deadline = CallDeadline(timeout)
            with slot.claim(deadline, deadline.expires):
                await asyncio.sleep(3600)
        return await search.backend.call(operation, payload, timeout)

    async def visits():
        results = []
        for _ in range(4):
            try:
                await search.reranker.rank_passages(
                    ["water"], ["text"], call, time.monotonic() + 8
                )
            except BackendTimeout:
                results.append("timeout")
            else:
                results.append("ranked")
        return results

    assert simulate(visits())[0] == ["timeout", "ranked"] * 2
    assert asked == [SECOND, SECOND]


def test_a_backend_without_shared_slots_admits_one_ranking():
    backend = ConversationFixture()
    ranker = RetrievalEngine(backend, engine().settings).reranker

    async def search():
        async def rank(*_):
            with pytest.raises(Busy):
                await ranker.rank_passages(["q"], ["a"], rank, 10)
            return rank_scores([1])

        return await ranker.rank_passages(["q"], ["a"], rank, 10)

    assert simulate(search())[0] == ([0], [1])


def test_the_default_search_only_asks_the_first_copy():
    copies = Copies(**{SECOND: fails(RuntimeError("unexpected second copy"))})
    copies.ranker = Reranker(None, copies.ranker.cache)
    simulate(copies.rank(["water"] * 40))
    assert len(copies.sent) == 2
    assert not copies.failed


@pytest.mark.parametrize("external", [False, True])
def test_the_clock_and_version_follow_the_service(monkeypatch, external):
    headers = [
        (PROMPT_DIGEST_HEADER.lower(), "a" * 64),
        (MODEL_DIGEST_HEADER.upper(), "b" * 64),
    ]
    address = "https://rank.example.org"
    if external:
        monkeypatch.setenv("SEARCH_API_RERANKER_ADDRESS", address + "/")
    else:
        monkeypatch.delenv("SEARCH_API_RERANKER_ADDRESS", raising=False)
    monkeypatch.setattr(
        backend_operations, "service_address", lambda *_: address
    )
    observed = []

    def send(_role, _transport, request, **_):
        assert request.url == address + "/rerank"
        observed.append(dict(request.headers))
        body = json.dumps(rank_scores([1])).encode()
        return HTTPResponse(200, tuple(headers), body, request.url)

    monkeypatch.setattr(backend_operations, "send_model", send)
    payload = {"query": "water", "passages": ["river"]}
    config = engine().settings
    reply = backend_operations.run("rerank", payload, config)
    assert (DEADLINE_HEADER in observed[0]) is not external
    assert reply["_reranker_digests"] == ["b" * 64, "a" * 64]
    headers.append(headers[0])
    reply = backend_operations.run("rerank", payload, config)
    assert reply["order"] == [0]
    assert "_reranker_digests" not in reply
    headers.pop()
    headers[0] = (PROMPT_DIGEST_HEADER, "z" * 64)
    assert "_reranker_digests" not in backend_operations.run(
        "rerank", payload, config
    )
