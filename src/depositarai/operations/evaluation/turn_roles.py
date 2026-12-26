"""Replay recorded turns through the numbered-mention planner path.

Each input line is a JSON object with a query and optional id, state, context
and shown records. Other keys, such as expected results, are not read.

Compare two versions by the number of right states. The output has the changes
that the page shows, so only an error outside them goes unnoticed.
"""

import argparse
import json
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import Any

from pydantic import Field

from depositarai.api.conversation.changes import condition_changes
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.ask import (
    Order,
    Reply,
    Values,
    generate,
    planner_request,
    read_reply,
)
from depositarai.api.conversation.turn.mentions import (
    committed_year,
    read_mentions,
)
from depositarai.api.conversation.wire.types import SearchState, ShownRecord
from depositarai.api.retrieval.schemas import QueryContext
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.api.shared.schemas import StrictModel
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.ollama import AnswerModelClient
from depositarai.query_text import checked_query
from depositarai.serialization import strict_json


class RecordedTurn(StrictModel):
    id: str | int | None = None
    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    state: SearchState = Field(default_factory=SearchState)
    context: QueryContext | None = None
    shown: list[ShownRecord] = Field(default_factory=list, max_length=20)


def rotated(places: int, values: Values) -> Values:
    """Move every enum value forward by the same number of places."""
    start = places % len(values)
    return (*values[start:], *values[:start])


def reply_order(raw: str, schema: dict[str, Any]):
    """Compare the written order with the menu, before any role is applied."""
    answer = strict_json(raw.encode())
    fields = schema.get("anyOf", [schema])[0]["properties"]
    order = list(answer)
    roles = list(answer["roles"])
    return {
        "field_order": order,
        "role_order": roles,
        "field_mismatch": order != list(fields),
        "role_mismatch": roles != list(fields["roles"]["properties"]),
    }


def replay(
    planner: AnswerModelClient, turn: RecordedTurn, order: Order
) -> dict[str, Any]:
    """Run one turn and account for everything the planner returned."""
    query = checked_query(turn.query)
    context = turn.context.model_dump() if turn.context else None
    year = committed_year(turn.state.time)
    mentions = read_mentions(query, context, year)
    shown = {record.rank: record.title for record in turn.shown}
    request = planner_request(query, turn.state, mentions, shown, order)
    result = generate(planner, request)
    raw = result["visible_output"]
    error, reply = None, Reply()
    if result["status"] != "ok":
        error = "planner_incomplete"
    else:
        try:
            reply = read_reply(raw, query, turn.state, mentions, shown)
        except ValueError:
            error = "planner_invalid_output"
    applied = apply_roles(
        turn.state, mentions, reply.roles, reply.topic, reply.kind
    )
    changes = condition_changes(turn.state, applied.state)
    return {
        "id": turn.id,
        "query": query,
        "error": error,
        **asdict(reply),
        "mentions": {
            key: {**asdict(mention), "placed": placement}
            for (key, placement), mention in zip(
                applied.placed.items(), mentions, strict=True
            )
        },
        "state": applied.state.model_dump(),
        "changes": changes.model_dump() if changes else None,
        "notices": [str(notice) for notice in applied.notices],
        "raw": raw,
        **(reply_order(raw, request.reply_schema) if not error else {}),
        "model_ms": result["model_http_ms"],
    }


def read_turns(lines: Iterable[str]) -> Iterator[RecordedTurn]:
    for line in lines:
        if line.strip():
            row = strict_json(line.encode())
            known = RecordedTurn.model_fields.keys() & row.keys()
            yield RecordedTurn.model_validate({key: row[key] for key in known})


def main(
    argv: Sequence[str] | None = None, planner: AnswerModelClient | None = None
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("turns", type=Path, help="JSONL file of turns")
    parser.add_argument("output", type=Path, help="new JSONL file")
    parser.add_argument(
        "--rotate-enums",
        type=int,
        default=0,
        metavar="N",
        help="start every enum at its Nth value to measure position bias",
    )
    args = parser.parse_args(argv)
    turns = list(read_turns(args.turns.read_text("utf-8").split("\n")))
    planner = planner or AnswerModelClient(
        ModelTransport("answer", keep_alive=-1)
    )
    order = partial(rotated, args.rotate_enums)
    failed = fields = roles = 0
    # Without a clock, 去年 and other relative periods only reach a notice.
    clockless = [turn.context for turn in turns].count(None)
    with args.output.open("x", encoding="utf-8") as output:
        for turn in turns:
            row = replay(planner, turn, order)
            failed += row["error"] is not None
            fields += row.get("field_mismatch", False)
            roles += row.get("role_mismatch", False)
            print(json.dumps(row, ensure_ascii=False), file=output, flush=True)
    print(
        f"turns={len(turns)} unreadable={failed} without_clock={clockless} "
        f"field_mismatches={fields} role_mismatches={roles}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
