"""Build planner inputs and read replies with numbered roles."""

import json

from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.ask import reply_schema
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.reply import Reading, read_reply
from depositarai.api.conversation.wire.types import SearchState
from tests.api.conversation.fixtures.applied import IBIS as IBIS_FIELDS
from tests.support.dataset_fixtures import with_usual

SHOWN = {1: "朱鷺族群調查", 2: "水獺目擊紀錄"}
IBIS = SearchState.model_validate(IBIS_FIELDS)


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
    reading = reading or Reading()
    mentions = read_mentions(query)
    schema = reply_schema(
        state, mentions, shown, query=query, earlier=reading.earlier
    )
    text = json.dumps(with_usual(reply, schema), ensure_ascii=False)
    return read_reply(text, query, state, mentions, shown, reading)


def commit_reply(query, state, **fields):
    """Read a reply like `replied`, and apply it to the search."""
    reply = replied(query, state, {}, **fields)
    return apply_roles(
        state,
        reply.mentions,
        reply.roles,
        reply.topic,
        reply.kind,
        reply.limits,
    )
