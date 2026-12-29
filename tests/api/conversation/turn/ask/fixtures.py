"""Build planner inputs and read replies with numbered roles."""

import json

from depositarai.api.conversation.turn.ask import Reading, read_reply
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.types import SearchState

YILAN = "10002"
CLOCK = {
    "reference_time": "2025-06-18T09:00:00+08:00",
    "timezone": "Asia/Taipei",
}

SHOWN = {1: "朱鷺族群調查", 2: "水獺目擊紀錄"}
IBIS = SearchState.model_validate(
    {
        "topic": "朱鷺",
        "time": {"start": "2004", "end": "2009"},
        "formats": {"mode": "any", "include": ["KML"], "exclude": ["PDF"]},
        "place": f"prefer:{YILAN}",
    }
)


def enums(schema):
    """Collect every closed vocabulary in the schema."""
    if isinstance(schema, dict):
        if "enum" in schema:
            yield schema["enum"]
        schema = list(schema.values())
    if isinstance(schema, list):
        for item in schema:
            yield from enums(item)


FROGS = SearchState.model_validate(
    {"topic": "frogs", "formats": {"include": ["PDF"]}}
)


def replied(query, state=FROGS, shown=SHOWN, *, reading=None, **reply):
    """Read a reply whose roles are numbered in the order given."""
    if isinstance(roles := reply.get("roles"), list):
        reply["roles"] = {str(n): role for n, role in enumerate(roles, 1)}
    text = json.dumps(reply, ensure_ascii=False)
    mentions = read_mentions(query)
    return read_reply(
        text, query, state, mentions, shown, reading or Reading()
    )
