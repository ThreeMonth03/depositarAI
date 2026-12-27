"""Keep a conversation's query data no longer than the conversation."""

import asyncio
from collections import OrderedDict
from collections.abc import Mapping
from contextvars import Context
from typing import Any, TypeGuard

from .admission import ScoreCacheSessionKey

# The most values that one process keeps of each kind.
CacheKey = tuple[str | None, str | int] | tuple[str, str, str, str, bytes]
SIZES = {"score": 2048, "translation": 256}


def has_time_left(
    session: ScoreCacheSessionKey | None,
) -> TypeGuard[ScoreCacheSessionKey]:
    return session is not None and session.seconds_left() > 0


class SessionCache:
    """Values that later turns reuse, by kind, until their session ends.

    Every key is a tuple that starts with the key of its session.
    """

    def __init__(self):
        self.kinds = {kind: OrderedDict() for kind in SIZES}

    def get(self, kind: str, key: CacheKey):
        """Return a kept value, or None."""
        kept = self.kinds[kind]
        if key not in kept:
            return None
        kept.move_to_end(key)
        return kept[key][0]

    def discard_scores(self, session: ScoreCacheSessionKey):
        """Forget all scores of one conversation and cancel their expiry."""
        kept = self.kinds["score"]
        for key in tuple(kept):
            if key[0] == session.key:
                kept.pop(key)[1].cancel()

    def put(
        self,
        kind: str,
        session: ScoreCacheSessionKey | None,
        values: Mapping[CacheKey, Any],
    ):
        """Keep values; the least recently used ones of the kind give way."""
        if not has_time_left(session):
            return
        kept = self.kinds[kind]
        for key, value in values.items():
            if key in kept:
                kept.pop(key)[1].cancel()
            timer = asyncio.get_running_loop().call_later(
                session.seconds_left(), kept.pop, key, None, context=Context()
            )
            kept[key] = value, timer
            if len(kept) > SIZES[kind]:
                kept.popitem(last=False)[1][1].cancel()
