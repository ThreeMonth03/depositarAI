"""Assemble the Lua programs for atomic session operations in Redis."""

from pathlib import Path


def _read(name: str):
    return (Path(__file__).with_name("redis_lua") / name).read_text(
        encoding="utf-8"
    )


_FORGET = _read("forget.lua")
_EXPIRY = _read("expiry.lua")

# From KEYS[4] on come the indexes: the site, the owner if ARGV[3] is 1, and
# the network. ARGV[5] and the following are their limits, in the same order.
CREATE = _FORGET + _EXPIRY + _read("create.lua")

CLAIM_TRACE_SLOT = _EXPIRY + _read("claim_trace_slot.lua")

# The attempts have their own key, so that a claim doesn't change the record.
# Checking the version and taking the lease happen together.
CLAIM = _EXPIRY + _read("claim.lua")

# The record is the commit point. All other writes update existing keys
# only. A partial failure can reserve a slot longer, never revive a search
# or drop an attempt fence before its record expires.
EXTEND = _EXPIRY + _read("extend.lua")

UPDATE = _read("update.lua")

RELEASE = _read("release.lua")

READ_TURN = _EXPIRY + _read("read_turn.lua")

# The help reply has one bounded slot per session. Its prefix binds it to
# the primary attempt. Only the claimant can write, and only a reader of
# the same idle session can take it, even across workers.
SAVE_HELP = _read("save_help.lua")

TAKE_HELP = _read("take_help.lua")

SAVE_SNAPSHOT = _EXPIRY + _read("save_snapshot.lua")

CLEAR = _FORGET + _read("clear.lua")

SAVE_FEEDBACK = _read("save_feedback.lua")
