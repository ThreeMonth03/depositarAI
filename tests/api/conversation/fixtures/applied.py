"""Run a turn and display its conditions for the role tests."""

from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.types import SearchState
from depositarai.catalog.choices import CATALOG_FIELDS
from tests.api.conversation.fixtures.mentions import CLOCK

YILAN = "10002"
HUALIEN = "10015"

IBIS = {
    "topic": "朱鷺",
    "time": {"start": "2004", "end": "2009"},
    "formats": {"mode": "any", "include": ["KML"], "exclude": ["PDF"]},
    "place": f"prefer:{YILAN}",
}


def run(query, roles, topic=None, kind="refine", state=None):
    mentions = read_mentions(query, CLOCK)
    assert len(roles) == len(mentions), [m.text for m in mentions]
    numbered = {str(n): role for n, role in enumerate(roles, 1)}
    previous = SearchState.model_validate(state or {})
    return apply_roles(previous, mentions, numbered, topic, kind)


def conditions(state):
    """Shorten the state for the tables below."""
    short = {}
    if state.time:
        short["time"] = f"{state.time.start}/{state.time.end}"
    if state.unapplied_time:
        short["lunar"] = state.unapplied_time.text
    for field in ("formats", "extensions", *CATALOG_FIELDS):
        if group := getattr(state, field):
            joiner = "&" if group.mode == "all" else "|"
            short[field] = joiner.join(group.include) + "".join(
                f"-{value}" for value in group.exclude
            )
    if state.place:
        short["place"] = state.place
    return short


def omitted_labels(notices):
    return [
        label["value"]
        for notice in notices
        for item in notice.items
        if item["code"] == "conditions_omitted"
        for label in item["params"]["labels"]
    ]
