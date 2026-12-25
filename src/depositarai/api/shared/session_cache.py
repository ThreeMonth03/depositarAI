"""Keep a conversation's query data no longer than the conversation."""

import asyncio
from collections import OrderedDict

from .admission import ScoreSession

# The most values that one process keeps of each kind.
SIZES = {"score": 2048, "translation": 256}


def has_time_left(session: ScoreSession | None) -> bool:
    return session is not None and session.seconds_left() > 0


class SessionCache:
    """Values that later turns reuse, by kind, until their session ends.

    Every key is a tuple that starts with the key of its session.
    """

    def __init__(self):
        self.kinds = {kind: OrderedDict() for kind in SIZES}

    def get(self, kind, key):
        """Return a kept value, or None."""
        kept = self.kinds[kind]
        if key not in kept:
            return None
        kept.move_to_end(key)
        return kept[key][0]

    def put(self, kind, session, values):
        """Keep values; the least recently used ones of the kind give way."""
        if not has_time_left(session):
            return
        kept = self.kinds[kind]
        for key, value in values.items():
            if key in kept:
                kept.pop(key)[1].cancel()
            timer = asyncio.get_running_loop().call_later(
                session.seconds_left(), kept.pop, key, None
            )
            kept[key] = value, timer
            if len(kept) > SIZES[kind]:
                kept.popitem(last=False)[1][1].cancel()
