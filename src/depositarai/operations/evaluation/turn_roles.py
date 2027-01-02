"""Replay recorded turns through the numbered-mention planner path.

Write one JSON object per line. Only query is required. Other keys are ignored.
Record id, query, state, context, map_area, record_question,
previous_dataset_ids and shown. Record supports_place, empty_choices and
publisher_names from the facets. Older records can use catalog.publisher
instead of publisher_names.
Without supports_place the replay assumes areas work and marks places_reread.
Set overruled when the planner had to confirm a search. With reference_ids
the site skips the planner unless overruled is true.

Compare two versions by the number of right states. The output has the changes
that the page shows, so only an error outside them goes unnoticed.
"""

import argparse
import asyncio
import json
import sys
import time
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from pydantic import Field

from depositarai.api.conversation.actions import apply_plan
from depositarai.api.conversation.catalog_counts import count_scope
from depositarai.api.conversation.changes import condition_changes
from depositarai.api.conversation.commit import PlannedSearch
from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.conversation_backend import (
    plan_reply,
    planner_client,
)
from depositarai.api.conversation.message import (
    Judged,
    MessageReading,
    ReadMessage,
)
from depositarai.api.conversation.planning import (
    NoPlan,
    PlannerDecision,
    PlanSearch,
    Question,
    catalog_kinds,
    reference_plan,
)
from depositarai.api.conversation.turn import roles
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.ask import (
    Before,
    Order,
    PlannerRequest,
    Values,
    generate,
    planner_request,
)
from depositarai.api.conversation.turn.reply import Reading, Reply, read_reply
from depositarai.api.conversation.wire.types import (
    MapArea,
    SearchState,
    ShownRecord,
    TurnRequest,
)
from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.schemas import QueryContext
from depositarai.api.shared.backend_contract import (
    BackendFailure,
    BackendTimeout,
    CallDeadline,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.model_calls import ModelCalls
from depositarai.api.shared.model_slots import (
    ModelSlots,
    current_model_slots,
    model_caller,
)
from depositarai.api.shared.schemas import StrictModel
from depositarai.catalog.publishers import names_from_labels
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.ollama import AnswerModelClient
from depositarai.serialization import strict_json


def capture_date():
    """Record the UTC day on the capture host before the model call."""
    return datetime.now(UTC).date().isoformat()


class RecordedTurn(StrictModel):
    id: str | int | None = None
    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    state: SearchState = Field(default_factory=SearchState)
    context: QueryContext | None = None
    shown: list[ShownRecord] = Field(default_factory=list, max_length=20)
    catalog: dict[str, list[str]] | None = None
    supports_place: bool | None = None
    empty_choices: list[str] = Field(default_factory=list)
    publisher_names: dict[str, list[str]] | None = None
    map_area: MapArea | None = None
    record_question: str | None = None
    previous_dataset_ids: list[str] = Field(default_factory=list)
    overruled: bool = False
    reference_ids: list[str] = Field(default_factory=list)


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


def _format_effects(request: PlannerRequest, read: MessageReading):
    """Show consequences only for one uncontested file format."""
    if len(read.condition_mentions) != 1 or not read.state.has_search:
        return request
    (mention,) = read.condition_mentions
    if mention.field != "formats" or not mention.values:
        return request
    message = json.loads(request.message)
    slot = message["conditions"].get("1")
    if not slot:
        return request
    effects = _effects(read, slot["roles"])
    if not effects:
        return request
    slot["effects"] = effects
    return request.model_copy(
        update={"message": json.dumps(message, ensure_ascii=False)}
    )


def _effects(read: MessageReading, roles: Sequence[str]):
    effects: dict[str, str] = {}
    for role in roles:
        if role in {"topic", "unsure"}:
            continue
        applied = apply_roles(
            read.state, read.condition_mentions, {"1": role}, None, "refine"
        )
        if applied.placed["1"] != "state":
            continue
        group = applied.state.formats
        if not group:
            effects[role] = "any format"
            continue
        join = " and " if group.mode == "all" else " or "
        parts = [join.join(group.include)] if group.include else []
        effects[role] = ", ".join(parts + [f"no {v}" for v in group.exclude])
    return effects


def _ask(
    planner: AnswerModelClient | None, request: PlannerRequest, *, think: str
):
    """Ask this planner, or the model that the site would ask."""
    return generate(planner or planner_client(request), request, think=think)


class _Replay:
    """Supply the planner backend, recording each attempt in order."""

    def __init__(
        self,
        planner: AnswerModelClient | None,
        read: MessageReading,
        hints: bool,
        think: str,
    ):
        self.planner = planner
        self.read = read
        self.hints = hints
        self.think = think
        self.slots = ModelSlots()
        self.counts = ModelCalls()
        self.calls: list[dict[str, Any]] = []

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        if operation != "conversation_plan":
            raise ValueError("expected a planner request")
        request = PlannerRequest.model_validate(payload)
        if self.hints:
            request = _format_effects(request, self.read)
        call: dict[str, Any] = {
            "second_try": request.second_try,
            "retry_reason": self.counts.retry_reason,
        }
        self.calls.append(call)
        # ModelTransport uses the caller's deadline through the model slot.
        token = current_model_slots.set(self.slots)
        start = time.monotonic()
        try:
            result = CallDeadline(timeout).run(
                partial(_ask, think=self.think), self.planner, request
            )
            raw = result["visible_output"]
            call.update(
                raw=raw,
                status=result["status"],
                model_ms=result["model_http_ms"],
            )
        except (
            TimeoutError,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            BackendFailure,
        ) as error:
            call["status"] = (
                "timeout"
                if isinstance(error, (BackendTimeout, TimeoutError))
                else "failed"
            )
            raise BackendFailure("planner call failed") from error
        else:
            return plan_reply(request, result)
        finally:
            current_model_slots.reset(token)
            call.setdefault("model_ms", (time.monotonic() - start) * 1000)

    async def decide(
        self,
        turn: RecordedTurn,
        request: TurnRequest,
        judged: Judged,
        exact: PlannerDecision | None,
    ):
        now = time.monotonic()
        # The decision and application steps need only the fixed records and
        # the planner. No catalog, retrieval, scope or answer calls run here.
        settings = Settings("a" * 40, "b" * 64, Path(), Path())
        context = TurnContext(
            settings,
            self,
            RetrievalEngine(None, settings),
            request,
            "replay",
            arrived=now,
            started=now,
        )
        if exact is None:
            with model_caller(None, self.counts):
                _, decision = await PlanSearch().decide(
                    context, judged, turn.shown
                )
        else:
            decision = exact
        row = {
            "id": turn.id,
            "query": request.query,
            "places_reread": turn.supports_place is None,
            "calls": self.calls,
            "state": turn.state.model_dump(),
            "notices": [],
            "record": None,
            "latest_first": False,
        }
        if isinstance(decision, Question):
            return {**row, "kind": "record_question", "record": decision.rank}
        # Some edits go on without the planner, which then decided nothing.
        if isinstance(decision, NoPlan) or context.failure_codes:
            return {**row, "kind": "unavailable"}
        if not isinstance(decision, PlannerDecision):
            return {**row, "kind": "unsafe"}
        if decision.plan.kind in roles.COUNT_KINDS:
            scope = count_scope(request, decision.judged.read, decision.plan)
            return {
                **row,
                "kind": decision.plan.kind,
                "count_scope": scope.model_dump()
                if scope is not None
                else None,
            }
        applied = apply_plan(request, decision)
        if not isinstance(applied, PlannedSearch):
            return {**row, "kind": "clarify", "notices": list(applied.notices)}
        return {
            **row,
            "kind": applied.plan.action,
            "state": applied.state.model_dump(),
            "exact_ids": list(applied.exact_ids),
            "notices": list(applied.notices),
            "latest_first": applied.latest_first,
        }


def replay(
    planner: AnswerModelClient | None,
    turn: RecordedTurn,
    order: Order = tuple,
    *,
    production: bool = False,
    hints: bool = False,
    think: str = "low",
) -> dict[str, Any]:
    """Replay the first answer or the decision with retries and overrides."""
    request = TurnRequest(
        query=turn.query,
        state=turn.state,
        context=turn.context,
        map_area=turn.map_area,
        record_question=turn.record_question,
        previous_dataset_ids=turn.previous_dataset_ids
        or [record.dataset_id for record in turn.shown],
    )
    names = (
        {key: tuple(values) for key, values in turn.publisher_names.items()}
        if turn.publisher_names is not None
        else names_from_labels((turn.catalog or {}).get("publisher", ()))
    )
    read = ReadMessage.read_conditions(
        request,
        supports_place=turn.supports_place is not False,
        empty_choices=turn.empty_choices,
        publisher_names=names,
        reference_ids=tuple(turn.reference_ids),
    )
    allowed = (
        roles.OVERRULED_KINDS
        if turn.overruled
        else catalog_kinds(read.state, request.previous_dataset_ids)
    )
    judged = Judged(read, allowed)
    exact = None if turn.overruled else reference_plan(request.query, judged)
    if production:
        runner = _Replay(planner, read, hints, think)
        return asyncio.run(runner.decide(turn, request, judged, exact))
    query, state, mentions = request.query, read.state, read.condition_mentions
    if exact:
        applied = apply_plan(request, exact)
        changes = condition_changes(turn.state, applied.state)
        return {
            "id": turn.id,
            "query": query,
            "places_reread": turn.supports_place is None,
            "error": None,
            **asdict(exact.plan),
            "mentions": {},
            "state": applied.state.model_dump(),
            "exact_ids": list(exact.judged.exact_ids),
            "changes": changes.model_dump() if changes else None,
            "notices": list(applied.notices),
            "raw": None,
            "model_ms": 0,
        }
    shown = {record.rank: record.title for record in turn.shown}
    question = planner_request(
        query,
        state,
        mentions,
        shown,
        order,
        before=Before(request.record_question if shown else None),
        allowed=allowed,
    )
    result = _ask(planner, question, think=think)
    raw = result["visible_output"]
    error, reply = plan_reply(question, result).get("error"), Reply()
    if not error:
        try:
            reading = Reading(allowed, open_question=question.open_question)
            reply = read_reply(raw, query, state, mentions, shown, reading)
            mentions = reply.mentions
        except ValueError:
            error = "planner_invalid_output"
    applied = apply_roles(
        state, mentions, reply.roles, reply.topic, reply.kind, reply.limits
    )
    changes = condition_changes(turn.state, applied.state)
    return {
        "id": turn.id,
        "query": query,
        "places_reread": turn.supports_place is None,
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
        **(reply_order(raw, question.reply_schema) if not error else {}),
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
    order = partial(rotated, args.rotate_enums)
    failed = fields = roles = 0
    # Without a clock, 去年 and other relative periods only reach a notice.
    clockless = [turn.context for turn in turns].count(None)
    with args.output.open("x", encoding="utf-8") as output:
        for turn in turns:
            day = capture_date()
            row = replay(planner, turn, order)
            row["capture_date"] = day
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
