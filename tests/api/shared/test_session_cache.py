"""Keep a conversation's query data no longer than the conversation."""

import asyncio
import gc
import time
import weakref
from types import SimpleNamespace

import pytest

from depositarai.api.shared import admission, session_cache
from depositarai.api.shared.admission import ScoreCacheSessionKey
from depositarai.api.shared.stages import StageTrace, current_trace

A, B, C = (ScoreCacheSessionKey(key, 60_000) for key in "abc")


class Clock:
    """An event loop and a wall clock that a test moves by hand."""

    def __init__(self):
        self.now, self.timers = 0.0, {}

    def time(self):
        return self.now

    def call_later(self, delay, call, *args, context=None):
        name, due = object(), self.now + delay
        self.timers[name] = due, context, call, args
        return SimpleNamespace(cancel=lambda: self.timers.pop(name))

    def move(self, now):
        self.now = now
        for name, (due, context, call, args) in list(self.timers.items()):
            if due <= now:
                del self.timers[name]
                if context is None:
                    call(*args)
                else:
                    context.run(call, *args)


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(admission, "time", clock)
    monkeypatch.setattr(
        session_cache,
        "asyncio",
        SimpleNamespace(get_running_loop=lambda: clock),
    )
    return clock


def keep(cache, session, value, kind="score"):
    key = session and session.key
    cache.put(kind, session, {(key, 1): value})


def test_expiry_does_not_keep_the_stage_trace():
    async def check():
        cache = session_cache.SessionCache()
        session = ScoreCacheSessionKey("a", int(time.time() * 1000) + 60_000)
        token = current_trace.set(StageTrace())
        trace = weakref.ref(current_trace.get())
        try:
            keep(cache, session, "kept")
        finally:
            current_trace.reset(token)
        gc.collect()
        assert cache.get("score", ("a", 1)) == "kept"
        assert trace() is None

    asyncio.run(check())


def test_a_value_ends_with_its_session(clock):
    cache = session_cache.SessionCache()
    late = ScoreCacheSessionKey("late", 90_000)
    for session in (A, late):
        keep(cache, session, "kept")
        keep(cache, session, "translated", "translation")
    clock.move(59)
    assert cache.get("score", ("a", 1)) == "kept"
    clock.move(60)
    assert cache.get("score", ("a", 1)) is None
    assert cache.get("translation", ("a", 1)) is None
    assert cache.get("translation", ("late", 1)) == "translated"
    assert cache.get("score", ("late", 1)) == "kept"
    for session in (A, None):
        keep(cache, session, "too late")
    assert list(cache.kinds["score"]) == [("late", 1)]


def test_a_new_value_replaces_the_old_one_and_its_timer(clock):
    cache = session_cache.SessionCache()
    keep(cache, A, "old")
    clock.move(10)
    keep(cache, A, "new")
    assert cache.get("score", ("a", 1)) == "new"
    assert len(clock.timers) == 1


def test_the_least_recently_used_value_of_a_kind_gives_way(clock, monkeypatch):
    monkeypatch.setitem(session_cache.SIZES, "score", 2)
    cache = session_cache.SessionCache()
    keep(cache, A, "another kind", "translation")
    keep(cache, A, "one")
    keep(cache, B, "two")
    assert cache.get("score", ("a", 1)) == "one"
    keep(cache, C, "three")
    assert list(cache.kinds["score"]) == [("a", 1), ("c", 1)]
    assert cache.get("translation", ("a", 1)) == "another kind"
    assert len(clock.timers) == 3
