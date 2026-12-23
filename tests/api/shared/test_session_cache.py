"""Keep a conversation's query data no longer than the conversation."""

from types import SimpleNamespace

import pytest

from search.api.shared import admission, session_cache
from search.api.shared.admission import ScoreSession

A, B, C = (ScoreSession(key, 60_000) for key in "abc")


class Clock:
    """An event loop and a wall clock that a test moves by hand."""

    def __init__(self):
        self.now, self.timers = 0.0, {}

    def time(self):
        return self.now

    def call_later(self, delay, call, *args):
        name, due = object(), self.now + delay
        self.timers[name] = due, call, args
        return SimpleNamespace(
            when=lambda: due, cancel=lambda: self.timers.pop(name)
        )

    def move(self, now):
        self.now = now
        for name, (due, call, args) in list(self.timers.items()):
            if due <= now:
                del self.timers[name]
                call(*args)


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


def test_a_value_ends_with_its_session(clock):
    cache = session_cache.SessionCache()
    late = ScoreSession("late", 90_000)
    for session in (A, late):
        keep(cache, session, "kept")
    clock.move(59)
    assert cache.get("score", ("a", 1)) == "kept"
    clock.move(60)
    assert cache.get("score", ("a", 1)) is None
    assert cache.get("score", ("late", 1)) == "kept"
    assert not cache.accepts(A)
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


def test_a_forgotten_session_stays_empty(clock):
    cache = session_cache.SessionCache()
    kinds = ("score", "translation")
    for kind in kinds:
        for session in (A, B):
            keep(cache, session, "kept", kind)
    cache.forget(A)
    cache.forget(A)
    for kind in kinds:
        keep(cache, A, "from a request that was still running", kind)
        assert list(cache.kinds[kind]) == [("b", 1)]
    assert not cache.accepts(A)
    # Two for the values of B. One ends the refusal of A for both kinds.
    assert len(clock.timers) == 3
    clock.move(60)
    assert not cache.forgotten
    cache.forget(A)
    assert not cache.forgotten


def test_a_long_list_of_forgotten_sessions_refuses_all(clock, monkeypatch):
    monkeypatch.setattr(session_cache, "MAX_FORGOTTEN_SESSIONS", 1)
    cache = session_cache.SessionCache()
    other = ScoreSession("other", 90_000)
    cache.forget(A)
    assert cache.accepts(other)
    cache.forget(B)
    assert list(cache.forgotten) == ["b"]
    assert not cache.accepts(other)
    assert len(clock.timers) == 1
    clock.move(59)
    assert not cache.accepts(other)
    clock.move(60)
    assert cache.accepts(other)


def test_all_are_refused_until_the_last_unlisted_session_ends(
    clock, monkeypatch
):
    monkeypatch.setattr(session_cache, "MAX_FORGOTTEN_SESSIONS", 1)
    cache = session_cache.SessionCache()
    late, later = (ScoreSession(str(end), end) for end in (90_000, 99_000))
    for session in (late, A, B):
        cache.forget(session)
    clock.move(89)
    assert not cache.accepts(later)
    clock.move(90)
    assert cache.accepts(later)
