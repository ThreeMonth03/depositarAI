"""Keep a conversation's query data no longer than the conversation."""

import asyncio
from collections import OrderedDict

from .admission import ScoreSession

# The most values that one process keeps of each kind.
SIZES = {"score": 2048, "translation": 256}
MAX_FORGOTTEN_SESSIONS = 2048


class SessionCache:
    """Values that later turns reuse, by kind, until their session ends.

    Every key is a tuple that starts with the key of its session.
    """

    def __init__(self):
        self.kinds = {kind: OrderedDict() for kind in SIZES}
        self.forgotten = OrderedDict()
        self.refused_until = 0.0

    def accepts(self, session: ScoreSession | None) -> bool:
        """Whether the session still runs and has not been forgotten."""
        return (
            session is not None
            and session.seconds_left() > 0
            and session.key not in self.forgotten
            and asyncio.get_running_loop().time() >= self.refused_until
        )

    def get(self, kind, key):
        """Return a kept value, or None."""
        kept = self.kinds[kind]
        if key not in kept:
            return None
        kept.move_to_end(key)
        return kept[key][0]

    def put(self, kind, session, values):
        """Keep values; the least recently used ones of the kind give way."""
        if not self.accepts(session):
            return
        kept = self.kinds[kind]
        for key, value in values.items():
            _drop(kept, key)
            timer = asyncio.get_running_loop().call_later(
                session.seconds_left(), kept.pop, key, None
            )
            kept[key] = value, timer
            if len(kept) > SIZES[kind]:
                _drop(kept, next(iter(kept)))

    def forget(self, session):
        """Drop a session's values, and refuse those of running requests."""
        for kept in self.kinds.values():
            for key in [key for key in kept if key[0] == session.key]:
                _drop(kept, key)
        seconds = session.seconds_left()
        if seconds <= 0 or session.key in self.forgotten:
            return
        self.forgotten[session.key] = asyncio.get_running_loop().call_later(
            seconds, self.forgotten.pop, session.key, None
        )
        if len(self.forgotten) > MAX_FORGOTTEN_SESSIONS:
            # Refuse all sessions until the one that leaves the list has ended.
            _, timer = self.forgotten.popitem(last=False)
            self.refused_until = max(self.refused_until, timer.when())
            timer.cancel()


def _drop(kept, key):
    if key in kept:
        kept.pop(key)[1].cancel()
