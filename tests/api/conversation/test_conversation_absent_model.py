"""CPU-only checks for turns that have no usable model proposal."""

import asyncio
import json
import unittest
from contextlib import AsyncExitStack, nullcontext
from dataclasses import replace
from itertools import filterfalse, product
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from depositarai.api.conversation import planning
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.translation import MAX_TOPIC_CHARS
from depositarai.api.conversation.turn.ask import Before, planner_request
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.reply import (
    Reading,
    Reply,
    fitted_roles,
    read_reply,
)
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.api.retrieval.schemas import Conditions
from depositarai.api.shared.admission import Busy, FairQueue
from depositarai.api.shared.backend import (
    BackendBusy,
    BackendFailure,
    BackendTimeout,
)
from depositarai.api.shared.config import Settings
from depositarai.catalog.query import MAX_QUERY_CHARS, normalize_query
from depositarai.conditions.query import validate_conditions
from tests.support.dataset_fixtures import (
    PLAN,
    REFUSAL_CALLS,
    ConversationFixture,
    formats,
    in_memory,
)

TEXT_TRIGGERS = {
    "queue-full": None,
    "planner-busy": BackendBusy("synthetic planner busy"),
    "unreadable": {"error": "planner_incomplete"},
    "invalid": {
        "kind": "new_search",
        "topic": ["invalid"],
        "outside_schema": True,
    },
    "timeout": BackendTimeout("synthetic planner timeout"),
    "failure": BackendFailure("synthetic planner failure"),
}

QUERIES = {
    "topic": ("find dune transect data", "找沙丘樣線資料"),
    "topic-switch": (
        "switch to dune transects, only PDF",
        "改查沙丘樣線，只要 PDF",
    ),
    "time": ("dune transects, 2020 to 2022", "沙丘樣線，2020 年到 2022 年"),
    "file": ("dune transects, PDF only", "沙丘樣線，只要 PDF"),
    "extension": (
        "dune transects, only .tiff files",
        "沙丘樣線，只要 .tiff 檔案",
    ),
    "place": ("dune transects, Tainan City", "沙丘樣線，臺南市"),
    "distance": ("dune transects, within 5 km", "沙丘樣線，5 公里內"),
    "language": (
        "find English-language dune transect datasets",
        "找英文的沙丘樣線資料",
    ),
    "mixed": (
        "dune transects, 2020 to 2022, PDF only, Tainan City",
        "沙丘樣線，2020 年到 2022 年，只要 PDF，臺南市",
    ),
}

TOPICS = ("marsh surveys", "鹽沼調查")
CONTEXT = {"reference_time": "2026-08-10T01:00:00Z", "timezone": "Asia/Taipei"}
SETTINGS = Settings(
    "a" * 40, "b" * 64, Path("/synthetic-catalog"), Path("/unused"), True, 20
)


def prior_state(language: int):
    return {
        "topic": TOPICS[language],
        "time": {"start": "2024", "end": "2024"},
        "formats": formats(["CSV"]),
    }


def sweep_cases():
    for language, category, context, trigger in product(
        range(2), QUERIES, ("fresh", "committed"), TEXT_TRIGGERS
    ):
        yield (
            (language, category, context, trigger),
            TurnRequest(
                query=QUERIES[category][language],
                state=prior_state(language) if context != "fresh" else {},
                context=CONTEXT,
            ),
        )
    edits = {
        "topic": {"op": "repeat"},
        "time": {
            "op": "update",
            "value": {"group": "time", "start_year": 2021, "end_year": 2022},
        },
        "file": {
            "op": "update",
            "value": {
                "group": "formats_include",
                "mode": "any",
                "values": ["PDF"],
            },
        },
        "extension": {"op": "remove", "group": "extensions_include"},
        "place": {"op": "remove", "group": "place"},
        "language": {"op": "remove", "group": "language_include"},
    }
    for language, (category, edit) in product(range(2), edits.items()):
        yield (
            (language, category, "committed", "filter-bar"),
            (
                ConditionEditRequest(
                    state={
                        **prior_state(language),
                        "place": "region:南部",
                        "extensions": formats(["tiff"]),
                        "language": formats(["英文"]),
                    },
                    edit=edit,
                    context=CONTEXT,
                )
            ),
        )


def generated_variants():
    clauses = (
        ("keep the time range", "start fresh"),
        ("only PDF", "any file format is fine"),
        ("exclude 7.x builds", "no 6.x builds"),
        ("use French", "ignore language"),
        ("台南市優先", "排除臺南市"),
        ("2020 to 2022", "不限時間"),
    )
    full_state = {
        **prior_state(0),
        "place": "region:南部",
        "extensions": formats(["tiff"]),
        "publisher": formats(["Synthetic publisher"]),
        "data_type": formats(["Synthetic type"]),
        "language": formats(["英文"]),
    }
    for (a, b), separator, reverse, trigger in product(
        clauses, ("; ", "；", "。"), (False, True), TEXT_TRIGGERS
    ):
        first, second = (b, a) if reverse else (a, b)
        yield (
            (first, second, separator, trigger),
            TurnRequest(
                query=separator.join(
                    ("Find Vireo 8.0 水位資料", first, second)
                ),
                state=full_state,
                previous_search={"query": "old topic", "query_zh": "原主題"},
                map_area="county:67000" if trigger == "queue-full" else None,
                context=CONTEXT,
            ),
        )


class AbsentBackend(ConversationFixture):
    def __init__(self, proposal: dict[str, Any] | BackendFailure | None):
        super().__init__()
        self.plan = proposal

    async def call(
        self, operation: str, payload: dict[str, Any], timeout: float
    ):
        if operation == "conversation_plan":
            if self.plan is None:
                raise AssertionError("the queued-out turn called Propose")
            if isinstance(self.plan, Exception):
                self.calls.append((operation, payload, timeout))
                raise self.plan
        return await super().call(operation, payload, timeout)


def all_cases():
    return [*sweep_cases(), *generated_variants()]


def keeps_the_search(
    case: tuple[tuple[int | str, ...], TurnRequest | ConditionEditRequest],
):
    """A typed message cannot replace a search without a plan."""
    key, request = case
    return key[-1] != "filter-bar" and request.state.has_search


async def run_case(
    request: TurnRequest | ConditionEditRequest,
    trigger: str,
    *,
    scope: str = "search",
    retrieval_error: BackendFailure | None = None,
):
    backend = AbsentBackend(TEXT_TRIGGERS.get(trigger))
    backend.scope = {"decision": scope}
    backend.retrieval = retrieval_error
    engine = ConversationEngine(SETTINGS, backend, slots=FairQueue(waiting=0))
    with patch.object(FacetLabels, "supports_place", True):
        async with AsyncExitStack() as stack:
            if trigger == "queue-full":
                await stack.enter_async_context(engine.slots.claim("holder"))
            result = await engine.turn(request, "synthetic", "client")
    return result, backend.calls


def test_a_named_overflow_is_already_an_answer_to_the_planner():
    state = SearchState(topic="river")
    query = "also sediment"
    first = planning._Attempt({})
    empty = Reply("refine")
    omitted = replace(empty, left_out="sediment")
    assert planning._doubt(empty, first, query, state, ())
    assert not planning._doubt(omitted, first, query, state, ())


def test_a_cut_at_a_word_boundary_names_only_the_omitted_words():
    subject = "a" * (MAX_QUERY_CHARS - MAX_TOPIC_CHARS)
    extra = "b" * (MAX_TOPIC_CHARS - 1)
    plan = {"kind": "refine", "topic": None, "roles": {}}
    # The fallback takes its last character from the space before "depth".
    reply = read_reply(
        json.dumps(plan),
        extra + " depth",
        SearchState(topic=subject),
        (),
        {},
        Reading(own_topic=True),
    )
    assert reply.topic is None
    assert reply.left_out == extra


def test_only_a_current_search_can_return_to_five_earlier_ones():
    earlier = [SearchState(topic=f"River {n}") for n in range(5)]
    fields = {"query": "Go back", "earlier_searches": earlier}
    with pytest.raises(ValidationError, match="current search"):
        TurnRequest(**fields)
    state = SearchState(topic="Wind")
    sent = TurnRequest(state=state, **fields)
    assert sent.earlier_searches == earlier
    with pytest.raises(ValidationError):
        TurnRequest(
            query="Go back", state=state, earlier_searches=[*earlier, state]
        )


class EarlierSearchTests(unittest.TestCase):
    def return_to(self, plan, **fields):
        backend = ConversationFixture()
        backend.plan = plan
        engine = ConversationEngine(SETTINGS, backend)
        with patch("asyncio.to_thread", in_memory):
            reply = asyncio.run(engine.turn(TurnRequest(**fields), "test"))
        requests = [
            p for op, p, _ in backend.calls if op == "conversation_plan"
        ]
        self.assertEqual(1, len(requests))
        self.assertIn("earlier", json.loads(requests[0]["message"]))
        return reply.model_dump()

    def test_return_reads_all_the_clauses_and_keeps_the_old_filters(self):
        earlier = {"topic": "river", "formats": formats(["CSV"])}
        for query, topic, subject in (
            (
                "back to river, sediment, depth",
                "back to river, sediment, depth",
                "river sediment depth",
            ),
            ("Back to river", "RIVER", "river"),
            ("Back to river with GPS", "ＧＰＳ", "river GPS"),
            ("Back to that search, add depth", "river depth", "river depth"),
            ("Back to the estuary", "estuary", "river estuary"),
        ):
            with self.subTest(query=query):
                plan = {"kind": "refine", "back_to": 1, "topic": topic}
                result = self.return_to(
                    plan,
                    query=query,
                    state=prior_state(0),
                    earlier_searches=[earlier],
                )
                self.assertEqual("ok", result["status"])
                self.assertEqual(subject, result["state"]["topic"])
                self.assertEqual(
                    ["CSV"], result["state"]["formats"]["include"]
                )

    def test_the_planner_normalizes_the_added_words_before_deciding_kind(self):
        current = SearchState(topic="wind")
        earlier = SearchState(topic="river stations")
        reading = Reading(("refine", "count"), earlier=[earlier])
        for text, query, kind, topic in (
            (
                "ＧＰＳ",
                "Back to river stations, GPS",
                "refine",
                "river stations GPS",
            ),
            (
                "river stations depth",
                "Go back, add depth",
                "refine",
                "river stations depth",
            ),
            (
                "depth",
                "Go back, how many depth datasets?",
                "count",
                "river stations depth",
            ),
        ):
            plan = {"kind": kind, "topic": text, "back_to": 1, "roles": {}}
            reply = read_reply(
                json.dumps(plan), query, current, (), {}, reading
            )
            self.assertEqual("refine", reply.kind)
            self.assertEqual(topic, reply.topic)
            self.assertEqual(earlier, reply.base)

    def test_a_return_with_more_words_searches_the_earlier_subject(self):
        plan = {"kind": "count", "back_to": 1, "topic": "sediment"}
        result = self.return_to(
            plan,
            query="Back to the river, how many sediment datasets?",
            state=prior_state(0),
            earlier_searches=[{"topic": "river", "formats": formats(["PDF"])}],
        )
        self.assertEqual("ok", result["status"])
        self.assertEqual("river sediment", result["state"]["topic"])
        self.assertEqual(["PDF"], result["state"]["formats"]["include"])
        self.assertIsNone(result["state"]["time"])
        self.assertEqual("none", result["reason"])

    def test_return_keeps_a_name_in_another_language_out_of_the_subject(self):
        for query in ("Back to the OTTERS", "Back to my OTTERS"):
            plan = {"kind": "refine", "back_to": 1, "topic": "otters"}
            result = self.return_to(
                plan,
                query=query,
                state=prior_state(0),
                earlier_searches=[{"topic": "水獺"}],
            )
            self.assertEqual("水獺", result["state"]["topic"])
        result = self.return_to(
            {"kind": "refine", "back_to": 1, "topic": "水獺"},
            query="回水獺",
            state=prior_state(1),
            earlier_searches=[{"topic": "otters"}],
        )
        self.assertEqual("otters", result["state"]["topic"])

    def test_each_number_is_offered_for_the_search_that_can_use_it(self):
        earlier = {"topic": "river", "formats": formats(["CSV"])}
        for role, expected in (
            ("also", ["CSV", "PDF"]),
            ("only", ["PDF"]),
            ("remove", []),
        ):
            with self.subTest(role=role):
                plan = {"kind": "refine", "back_to": 1, "roles": {"1": role}}
                result = self.return_to(
                    plan,
                    query="Back to river, drop CSV"
                    if role == "remove"
                    else "Back to river, PDF",
                    state={"topic": "wind"},
                    earlier_searches=[earlier],
                )
                group = result["state"]["formats"]
                self.assertEqual(expected, group["include"] if group else [])
                self.assertEqual("river", result["state"]["topic"])

    def test_format_roles_depend_on_both_searches_then_on_the_chosen_one(self):
        earlier = {"topic": "river"}
        for role in ("only", "also"):
            result = self.return_to(
                {"kind": "refine", "back_to": 1, "roles": {"1": role}},
                query="Back to river, PDF",
                state=prior_state(0),
                earlier_searches=[earlier],
            )
            self.assertEqual(["PDF"], result["state"]["formats"]["include"])
            self.assertEqual([], result["notices"])
        result = self.return_to(
            {"kind": "refine", "back_to": 1, "roles": {"1": "remove"}},
            query="Back to river, drop CSV",
            state=prior_state(0),
            earlier_searches=[earlier],
        )
        self.assertIsNone(result["state"]["formats"])
        self.assertEqual(["未套用的條件：CSV。"], result["notices"])

    def test_a_signed_format_needs_nothing_to_replace(
        self,
    ):
        state = SearchState(topic="river")
        mentions = read_mentions("Back to river, format: PDF")
        for role in ("also", "only"):
            self.assertEqual(
                {"1": "include"}, fitted_roles({"1": role}, mentions, state)
            )
        removal = read_mentions("Back to river, drop CSV")
        self.assertEqual(
            {"1": "unsure"}, fitted_roles({"1": "remove"}, removal, state)
        )
        held = SearchState(topic="river", formats=formats(["PDF"]))
        self.assertEqual(
            {"1": "unsure"}, fitted_roles({"1": "also"}, mentions, held)
        )

    def test_the_message_offers_the_roles_of_the_earlier_list_too(self):
        query = "Back to river, format: PDF"
        saved = SearchState(topic="river", formats=formats(["CSV"]))
        request = planner_request(
            query,
            SearchState(topic="wind"),
            read_mentions(query),
            {},
            before=Before(searches=[saved]),
        )
        given = json.loads(request.message)["conditions"]["1"]["roles"]
        roles = request.reply_schema["properties"]["roles"]
        self.assertEqual(roles["properties"]["1"]["enum"], given)
        self.assertEqual({"also", "only", "unsure"}, set(given))

    def test_the_planner_can_keep_a_year_in_only_one_search(self):
        query = "回到水獺，2024年照舊，也要 PDF"
        current = SearchState.model_validate(prior_state(1))
        earlier = SearchState(topic="水獺")
        request = planner_request(
            query,
            current,
            read_mentions(query),
            {},
            before=Before(searches=[earlier]),
        )
        given = json.loads(request.message)["conditions"]
        roles = request.reply_schema["properties"]["roles"]
        self.assertEqual(["1", "2"], roles["required"])
        self.assertEqual(list(given), roles["required"])
        self.assertIn("also", given["2"]["roles"])
        self.assertNotIn("include", given["2"]["roles"])
        self.assertEqual(given["2"]["roles"], roles["properties"]["2"]["enum"])
        self.assertEqual(
            {"1": "unsure", "2": "include"},
            fitted_roles({"2": "also"}, read_mentions(query), earlier),
        )
        self.assertEqual(
            {"2": "also"},
            fitted_roles(
                {"1": "include", "2": "also"}, read_mentions(query), current
            ),
        )

    def test_an_earlier_subject_keeps_its_last_word_at_the_limit(self):
        addition = "depth"
        subject = "river " + "a" * (MAX_QUERY_CHARS - 7 - len(addition))
        for word, expected in (
            (addition, subject + " " + addition),
            ("depths", subject),
        ):
            plan = {"kind": "refine", "back_to": 1, "topic": word}
            result = self.return_to(
                plan,
                query=f"back to river, {word}",
                state=prior_state(0),
                earlier_searches=[{"topic": subject}],
            )
            self.assertEqual(expected, result["state"]["topic"])
            self.assertEqual(
                [] if word == addition else ["未套用的條件：depths。"],
                result["notices"],
            )

    def test_the_return_uses_the_same_numbers_for_a_month_and_a_format(self):
        plan = {
            "kind": "refine",
            "back_to": 1,
            "roles": {"1": "include", "2": "only"},
        }
        for date in ("3月", "3月20日"):
            # Without a year, the reader can only recognize the month.
            # The planner's number still belongs to the original span.
            reply = self.return_to(
                plan,
                query=f"回到洪水圖，只要{date}，改成 PDF",
                state=prior_state(1),
                earlier_searches=[{"topic": "洪水圖"}],
            )
            self.assertEqual("ok", reply["status"])
            self.assertIsNone(reply["state"]["time"])
            self.assertEqual(["PDF"], reply["state"]["formats"]["include"])
            self.assertEqual([f"未套用的條件：{date}。"], reply["notices"])

    def test_a_month_on_return_belongs_to_the_earlier_year(self):
        result = self.return_to(
            {"kind": "refine", "back_to": 1, "roles": {"1": "include"}},
            query="回到洪水圖，只要3月",
            state=prior_state(1),
            earlier_searches=[
                {"topic": "洪水圖", "time": {"start": "2019", "end": "2019"}}
            ],
        )
        self.assertEqual("2019-03", result["state"]["time"]["start"])
        self.assertEqual([], result["notices"])


class AbsentModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_absent_payload_only_uses_typed_condition_row(self):
        for key, request in filterfalse(keeps_the_search, all_cases()):
            trigger = key[-1]
            typed = isinstance(request, ConditionEditRequest)
            with self.subTest(case=key):
                with (
                    self.assertLogs("depositarai.api.conversation")
                    if not typed
                    else nullcontext()
                ):
                    result, calls = await run_case(request, trigger)
                (payload,) = [
                    body
                    for operation, body, _ in calls
                    if operation == "retrieve"
                ]
                text = request.query
                self.assertEqual(normalize_query(text), payload["query"])
                if typed:
                    expected = request.plan().apply(request.state)
                    self.assertEqual("ok", result.status)
                    self.assertEqual(expected, result.state)
                    sent = Conditions.model_validate(payload["conditions"])
                    for field in (
                        "formats",
                        "extensions",
                        "place",
                        "publisher",
                        "data_type",
                        "language",
                    ):
                        self.assertEqual(
                            getattr(sent, field), getattr(expected, field)
                        )
                    if expected.time:
                        self.assertEqual(
                            validate_conditions(
                                {"time": expected.time.model_dump()}
                            )["time"],
                            validate_conditions(
                                {"time": payload["conditions"]["time"]}
                            )["time"],
                        )
                    else:
                        self.assertIsNone(sent.time)
                    self.assertNotIn(
                        "conversation_plan", [op for op, _, _ in calls]
                    )
                else:
                    self.assertEqual({}, payload["conditions"])
                    self.assertEqual("degraded", result.status)
                    self.assertEqual(SearchState(topic=text), result.state)
                    self.assertIsNone(result.search.applied_conditions)
                    self.assertEqual("not_run", result.search.rerank_status)
                    self.assertEqual([], result.notices)
                    self.assertIsNone(result.followup_notice)
                    self.assertIn("沒有套用訊息中的條件", result.message)
                    self.assertIn("請使用結果上方的篩選條件", result.message)
                    self.assertIsNone(result.changes)

    async def test_an_earlier_search_needs_a_plan(self):
        for key, request in filter(keeps_the_search, all_cases()):
            with self.subTest(case=key):
                if key[-1] == "queue-full":
                    with self.assertRaisesRegex(Busy, "waiting line full"):
                        await run_case(request, key[-1])
                    continue
                with self.assertLogs("depositarai.api.conversation"):
                    result, calls = await run_case(request, key[-1])
                self.assertEqual("unavailable", result.status)
                self.assertEqual(request.state, result.state)
                self.assertIn("搜尋條件沒有改變", result.message)
                self.assertNotIn("retrieve", [op for op, _, _ in calls])

    async def test_typed_edit_does_not_parse_the_saved_plain_query(self):
        text = "Find Nova 5.0 flood tables. Exclude 4.x builds."
        result, _ = await run_case(TurnRequest(query=text), "queue-full")
        request = ConditionEditRequest(
            state=result.state,
            retrieval_text=result.retrieval_text,
            edit={
                "op": "add",
                "value": {
                    "group": "formats_include",
                    "mode": "any",
                    "values": ["CSV"],
                },
            },
        )
        with patch(
            "depositarai.api.conversation.cues.version_exclusion",
            side_effect=AssertionError(
                "the condition row parsed the saved text"
            ),
        ):
            edited, calls = await run_case(request, "filter-bar")
        self.assertEqual("ok", edited.status)
        (payload,) = [
            body for operation, body, _ in calls if operation == "retrieve"
        ]
        self.assertEqual(normalize_query(text), payload["query"])
        self.assertEqual({"formats": formats(["CSV"])}, payload["conditions"])
        self.assertIsNone(edited.followup_notice)

    async def test_scope_rejection_cannot_turn_into_an_absent_proposal(self):
        request = TurnRequest(query="dune transects, only PDF")
        result, calls = await run_case(request, "failure", scope="unsafe")
        self.assertEqual(
            ("rejected", "unsafe"), (result.status, result.reason)
        )
        self.assertEqual(REFUSAL_CALLS, [op for op, _, _ in calls])

    async def test_retrieval_failure_does_not_start_a_search(self):
        request = TurnRequest(query="tidal creeks, only PDF")
        with self.assertLogs("depositarai.api.conversation") as logs:
            result, _ = await run_case(
                request,
                "queue-full",
                retrieval_error=BackendFailure("synthetic"),
            )
        self.assertEqual("unavailable", result.status)
        self.assertEqual(request.state, result.state)
        degraded, failed = (
            json.loads(row.getMessage()) for row in logs.records
        )
        self.assertEqual(
            degraded,
            {
                "event": "conversation_degraded",
                "request_id": "synthetic",
                "cause": "waiting line full",
            },
        )
        self.assertEqual(
            failed,
            {
                "event": "conversation_failed",
                "request_id": "synthetic",
                "stage": "retrieval_unavailable",
            },
        )

    async def test_a_usable_model_proposal_can_choose_a_different_topic(self):
        backend = AbsentBackend({**PLAN, "topic": "transects of dunes"})
        engine = ConversationEngine(SETTINGS, backend)
        request = TurnRequest(query="dune transects, PDF only")
        result = await engine.turn(request, "synthetic")
        self.assertEqual("transects of dunes", result.state.topic)
        self.assertIn("conversation_plan", [op for op, _, _ in backend.calls])


if __name__ == "__main__":
    unittest.main()
