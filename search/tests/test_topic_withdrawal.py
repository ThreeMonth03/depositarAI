"""Deterministic withdrawal checks across planned and plain turns."""

import unittest

from search.api.conversation.contract import (
    SearchState,
    TurnRequest,
    TurnResponse,
)
from search.api.conversation.engine import ConversationEngine
from search.api.shared.admission import FairQueue
from search.tests.fixtures import (
    IDS,
    PLAN,
    ConversationFixture,
    formats,
    include,
)
from search.tests.test_conversation_decisions import decision
from search.tests.test_degraded_search import settings
from search.web.sessions import Session
from search.web.turn import _choice_reply, _commit

OLD_EN, OLD_ZH = "loom ledgers", "染坊帳冊"
NEW_EN, NEW_ZH = "spindle sketches", "織機草圖"
STATE = {
    "time": {"start": "2021", "end": "2021"},
    "formats": formats(["PDF", "XLSX"]),
}
KEEP = {**PLAN, "action": "refine", "topic": None}


class WithdrawalTests(unittest.IsolatedAsyncioTestCase):
    async def run_turn(self, query, old, plan=KEEP, **request_fields):
        request = TurnRequest(
            query=query, state={"topic": old, **STATE}, **request_fields
        )
        return await self.run_request(request, plan)

    async def run_request(self, request, plan, *, busy=False):
        backend = ConversationFixture()
        backend.plan = plan
        engine = ConversationEngine(
            settings(), backend, slots=FairQueue(waiting=0)
        )
        if busy:
            async with engine.slots.claim("other"):
                result = await engine.turn(request, "withdrawal", "current")
        else:
            result = await engine.turn(request, "withdrawal")
        return result, [(op, reply) for op, reply, _ in backend.calls]

    async def test_stale_planner_topic_is_replaced_without_replanning(self):
        for query, old, new in (
            (
                "I no longer need loom ledgers; find spindle sketches.",
                OLD_EN,
                NEW_EN,
            ),
            ("染坊帳冊不用了，織機草圖就好。", OLD_ZH, NEW_ZH),
            (
                'Drop "Loom ledgers, blue covers"; find spindle sketches.',
                '"Loom ledgers, blue covers"',
                NEW_EN,
            ),
        ):
            with self.subTest(query=query):
                result, calls = await self.run_turn(query, old)
                self.assertEqual(result.state, SearchState(topic=new, **STATE))
                self.assertEqual(
                    [
                        p["query"]
                        for op, p in calls
                        if op == "conversation_plan"
                    ],
                    [TurnRequest(query=query).query],
                )
                self.assertEqual(
                    [p["query"] for op, p in calls if op == "retrieve"], [new]
                )

    async def test_grounded_subject_keep_discards_old_retrieval_forms(self):
        plan = {
            **KEEP,
            "decisions": {
                "subject": decision("keep", "topic", source="previous"),
                "time": decision("keep", "time", source="previous"),
                "format": decision("keep", "formats", source="previous"),
                "place": decision("clear", OLD_EN),
            },
        }
        result, calls = await self.run_turn(
            "I no longer need loom ledgers; find spindle sketches instead.",
            OLD_EN,
            plan,
            previous_search={
                "query": OLD_EN,
                "query_zh": OLD_ZH,
                "query_en": ["weaving ledgers"],
            },
        )
        self.assertEqual(result.state, SearchState(topic=NEW_EN, **STATE))
        self.assertEqual(result.retrieval_text.query, NEW_EN)
        self.assertIsNone(result.retrieval_text.query_zh)
        self.assertEqual(result.retrieval_text.query_en, [])
        self.assertEqual(
            [p["query"] for op, p in calls if op == "retrieve"], [NEW_EN]
        )

    async def test_grounded_replacements_keep_main_search_behavior(self):
        cases = (
            ("Drop loom ledgers; find spindle sketches?", OLD_EN, NEW_EN),
            ("染坊帳冊不用了，能幫我找織機草圖嗎？", OLD_ZH, NEW_ZH),
            ("Drop loom ledgers; retrieve spindle sketches.", OLD_EN, NEW_EN),
            ("染坊帳冊不用了，改成織機草圖。", OLD_ZH, NEW_ZH),
            (
                'Drop loom ledgers; find "Keep the Same Filters".',
                OLD_EN,
                "Keep the Same Filters",
            ),
            (
                "染坊帳冊不用了，改找《沿用原來的條件》。",
                OLD_ZH,
                "沿用原來的條件",
            ),
        )
        for query, old, new in cases:
            with self.subTest(query=query):
                result, calls = await self.run_turn(
                    query, old, {**PLAN, "topic": new}
                )
                self.assertEqual(result.status, "ok")
                self.assertEqual(result.state, SearchState(topic=new))
                self.assertEqual(
                    [p["query"] for op, p in calls if op == "retrieve"], [new]
                )

    async def test_grounded_plan_controls_condition_retention(self):
        cases = (
            (
                "Drop loom ledgers; find spindle sketches "
                "and keep the same filters.",
                OLD_EN,
                NEW_EN,
                "refine",
                STATE,
            ),
            (
                "染坊帳冊不用了，改找織機草圖並沿用舊條件。",
                OLD_ZH,
                NEW_ZH,
                "refine",
                STATE,
            ),
            (
                "Drop loom ledgers; find spindle sketches, "
                "no need to retain the same filters.",
                OLD_EN,
                NEW_EN,
                "new_search",
                {},
            ),
            (
                "染坊帳冊不用了，改找織機草圖，不必沿用原本的條件。",
                OLD_ZH,
                NEW_ZH,
                "new_search",
                {},
            ),
        )
        for query, old, new, action, conditions in cases:
            with self.subTest(query=query):
                result, _ = await self.run_turn(
                    query, old, {**PLAN, "topic": new, "action": action}
                )
                self.assertEqual(result.status, "ok")
                self.assertEqual(
                    result.state, SearchState(topic=new, **conditions)
                )

    async def test_question_then_same_topic_applies_requested_format(self):
        result, calls = await self.run_turn(
            "Skip loom ledgers? Find loom ledgers, CSV only.",
            OLD_EN,
            {**KEEP, "formats": include("CSV")},
        )
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.state.topic, OLD_EN)
        self.assertEqual(result.state.formats.include, ["CSV"])
        self.assertFalse(result.topic_withdrawn)
        self.assertEqual(
            [p["query"] for op, p in calls if op == "retrieve"], [OLD_EN]
        )

    async def test_non_withdrawals_keep_the_topic(self):
        for query, old in (
            ("Skip loom ledgers? Find loom ledgers, CSV only.", OLD_EN),
            ("Look for the title 'Notes; drop loom ledgers; index'.", OLD_EN),
            ("Search for No Longer Idle.", "No Longer Idle"),
            ("不用了解染坊帳冊的細節。", OLD_ZH),
            ("XLSX 不用了。", OLD_ZH),
            ("Drop the 2021 filter.", OLD_EN),
        ):
            with self.subTest(query=query):
                result, _ = await self.run_turn(query, old)
                self.assertEqual(result.state.topic, old)
                self.assertFalse(result.topic_withdrawn)

    async def test_plain_fallbacks_use_replacement_or_ask_what_next(self):
        for busy in (True, False):
            for query, old, new in (
                ("Drop loom ledgers; find spindle sketches.", OLD_EN, NEW_EN),
                ("染坊帳冊不用了，改找織機草圖。", OLD_ZH, NEW_ZH),
                (
                    "Could I download the loom ledgers? Drop loom ledgers.",
                    OLD_EN,
                    None,
                ),
                ("染坊帳冊不用了。", OLD_ZH, None),
            ):
                with self.subTest(query=query, busy=busy):
                    request = TurnRequest(
                        query=query, state={"topic": old, **STATE}
                    )
                    result, calls = await self.run_request(
                        request, {"error": "planner_invalid_output"}, busy=busy
                    )
                    self.assertEqual(result.state.topic, "")
                    self.assertTrue(result.topic_withdrawn)
                    self.assertEqual(
                        result.status,
                        "degraded" if new else "clarification_required",
                    )
                    self.assertEqual(
                        [p["query"] for op, p in calls if op == "retrieve"],
                        [new] if new else [],
                    )

    async def test_website_commits_api_retirement_with_distance_wording(self):
        pending = "查 2023 年 9 月到 2014 年。"
        for query, old in (
            ("Drop loom ledgers within 3 km.", OLD_EN),
            ("3公里以內的染坊帳冊不用了。", OLD_ZH),
        ):
            with self.subTest(query=query):
                result, calls = await self.run_turn(
                    query, old, pending=pending
                )
                self.assertEqual(
                    (result.status, result.reason),
                    ("clarification_required", "missing_topic"),
                )
                self.assertNotIn("retrieve", [op for op, _ in calls])
                session = Session(
                    0,
                    state=SearchState(topic=old, **STATE),
                    pending=pending,
                    previous_dataset_ids=(IDS[0],),
                )
                _commit(
                    session,
                    TurnResponse.model_validate_json(result.model_dump_json()),
                    query,
                )
                self.assertEqual(
                    (
                        session.state.topic,
                        session.pending,
                        session.previous_dataset_ids,
                    ),
                    ("", None, ()),
                )

    async def test_displayed_replacement_choice_keeps_the_conditions(self):
        query = (
            "染坊帳冊不用了，改找紡車圖樣或織機草圖，先問我，並沿用舊條件。"
        )
        plan = {
            **KEEP,
            "action": "clarify",
            "reason": "missing_topic",
            "clarification": {"options": ["紡車圖樣", NEW_ZH]},
        }
        result, _ = await self.run_turn(query, OLD_ZH, plan)
        session = Session(
            0,
            state=SearchState(topic=OLD_ZH, **STATE),
            previous_dataset_ids=(IDS[0],),
        )
        _commit(session, result, TurnRequest(query=query).query)
        self.assertEqual(session.state, SearchState(**STATE))
        self.assertEqual(session.previous_dataset_ids, ())
        data = TurnRequest(
            query="選項 2", state=session.state, pending=session.pending
        ).model_dump()
        _choice_reply(session, data)
        self.assertEqual(data["query"], NEW_ZH)
        self.assertEqual(
            SearchState.model_validate(data["state"]),
            SearchState(topic=NEW_ZH, **STATE),
        )
        selected, calls = await self.run_request(
            TurnRequest.model_validate(data), {**KEEP, "topic": NEW_ZH}
        )
        self.assertEqual(selected.status, "ok")
        self.assertEqual(selected.state, SearchState(topic=NEW_ZH, **STATE))
        self.assertEqual(
            [p["query"] for op, p in calls if op == "retrieve"], [NEW_ZH]
        )
