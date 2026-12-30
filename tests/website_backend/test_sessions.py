"""Check RAM session isolation, expiry and turn limits."""

import unittest
from pathlib import Path

from pydantic import ValidationError

from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.turn_plan import (
    CatalogTurnPlan,
    TurnPlan,
)
from depositarai.api.conversation.wire.turn_replies import (
    TRACE_ONLY,
    TurnResponse,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.website_backend.interactions import AnswerFeedback
from depositarai.website_backend.public_reply import browser_turn
from depositarai.website_backend.session_limits import MAX_QUESTIONS
from depositarai.website_backend.sessions import (
    Session,
    SessionError,
    Sessions,
)
from depositarai.website_backend.turn import _commit_catalog_turn
from depositarai.website_backend.user_turn import upstream_turn, user_turn
from tests.support.web_support import plain_search


class SessionTests(unittest.TestCase):
    def test_the_last_turn_can_still_receive_feedback(self):
        fields = {"action": "helpful", "proof": "a" * 32}
        AnswerFeedback(version=MAX_QUESTIONS, **fields)
        with self.assertRaises(ValidationError):
            AnswerFeedback(version=MAX_QUESTIONS + 1, **fields)

    def test_a_step_notice_reaches_the_transcript(self):
        reply = TurnResponse(
            status="ok",
            state=SearchState(topic="氣候"),
            message="",
            followup_notice="A",
            notices=["B"],
            revision="b" * 40,
            plan=TurnPlan(
                action="new_search",
                topic="氣候",
                time_op="keep",
                time=None,
                formats="keep",
            ),
            search=plain_search(),
        )
        self.assertNotIn("place", reply.plan.model_dump())
        shown = browser_turn(
            {
                "version": 1,
                "context_used": {
                    "reference_date": "2026-10-28",
                    "timezone": "Asia/Taipei",
                },
                "result": reply.model_dump(exclude=TRACE_ONLY),
            },
            Path("missing"),
        )
        self.assertEqual({"text": "A"}, shown["result"]["followup_notice"])
        self.assertEqual([{"text": "B"}], shown["result"]["notices"])

    def test_turn_locale_reaches_the_search_api(self):
        session = Session(expires=100, state=SearchState(topic="氣候"))
        store = Sessions()
        for body, locale in [
            ({"query": "climate"}, "en"),
            ({"edit": {"op": "repeat"}}, "zh-TW"),
        ]:
            payload = user_turn({"version": 0, "locale": locale, **body})
            turn = upstream_turn(payload, session, store, None)
            data = turn.model_dump()
            self.assertEqual(locale, data["locale"])
            self.assertEqual(locale, type(turn).model_validate(data).locale)
        with self.assertRaises(ValueError):
            user_turn({"version": 0, "locale": "fr", "query": "climate"})

    def test_place_edit_only_accepts_the_offered_name_and_code(self):
        store = Sessions()
        session = Session(
            expires=100,
            state=SearchState.model_validate(
                {
                    "topic": "中正區 道路",
                    "place_choices": {
                        "中正區": {
                            "topic": "道路",
                            "areas": ["near:10017010", "near:63000050"],
                        }
                    },
                }
            ),
        )
        value = {"group": "place_choice", "name": "中正區", "code": "63000050"}

        def submit(fields: dict[str, str]):
            payload = user_turn(
                {"version": 0, "edit": {"op": "add", "value": fields}}
            )
            context = {
                "reference_time": "2026-09-18T00:00:00Z",
                "timezone": "Asia/Taipei",
            }
            return upstream_turn(payload, session, store, context)

        for wrong in (
            {"code": "63000030"},
            {"name": "東區"},
            {"area": "county:63000050"},
            {"intent": "only"},
        ):
            with self.subTest(wrong=wrong), self.assertRaises(SessionError):
                submit(value | wrong)
        request = submit(value)
        self.assertIsInstance(request, ConditionEditRequest)
        session.state = request.plan().apply(session.state)
        self.assertEqual("near:63000050", session.state.place)
        with self.assertRaises(SessionError):
            submit(value)

    def test_catalog_reference_with_search_plan_starts_a_new_question(self):
        store = Sessions()
        session = store.get(store.create())
        session.record_question = "First question"
        reply = TurnResponse(
            status="ok",
            reason="catalog_reference",
            message="Which dataset?",
            revision="test",
            state=SearchState(),
            plan=TurnPlan(
                action="refine",
                topic=None,
                time_op="keep",
                time=None,
                formats="keep",
            ),
        )
        _commit_catalog_turn(session, reply, "New question")
        self.assertEqual(session.record_question, "New question")
        self.assertEqual(session.version, 1)
        reply.plan = CatalogTurnPlan(
            action="ask_about_identified_record",
            record_rank=1,
            continue_record_question=True,
        )
        _commit_catalog_turn(session, reply, "And the date?")
        self.assertEqual(session.record_question, "New question")
        self.assertEqual(session.version, 2)

    def test_unique_tokens_and_isolation(self):
        store = Sessions()
        a, b = store.create(), store.create()
        self.assertNotEqual(a, b)
        self.assertEqual(len(a), 43)
        store.get(a).state.topic = "private session"
        self.assertEqual(store.get(b).state.topic, "")

    def test_absolute_expiry_and_capacity(self):
        now = [0]
        store = Sessions(capacity=1, ttl=10, clock=lambda: now[0])
        token = store.create()
        store.begin(token, 0)
        with self.assertRaises(SessionError) as caught:
            store.create()
        self.assertEqual(caught.exception.status, 429)
        now[0] = 10
        with self.assertRaises(SessionError) as caught:
            store.get(token)
        self.assertEqual(caught.exception.status, 410)
        self.assertNotEqual(store.create(), token)

    def test_turn_limit_stale_version_and_busy(self):
        store = Sessions(max_turns=1)
        token = store.create()
        with self.assertRaises(SessionError) as caught:
            store.begin(token, 1)
        self.assertEqual(caught.exception.status, 409)
        item = store.begin(token, 0)
        with self.assertRaises(SessionError) as caught:
            store.begin(token, 0)
        self.assertEqual(caught.exception.status, 429)
        item.busy, item.version = False, 1
        with self.assertRaises(SessionError) as caught:
            store.begin(token, 1)
        self.assertEqual(caught.exception.status, 410)

    def test_an_outdated_question_is_not_told_to_wait(self):
        store = Sessions()
        token = store.create()
        # The first question ended, and the next one runs.
        store.begin(token, 0).busy = False
        store.items[token].version = 1
        store.begin(token, 1)
        # A second request for the first question arrives late.
        with self.assertRaisesRegex(SessionError, "session_changed"):
            store.begin(token, 0)

    def test_delete_is_idempotent(self):
        store = Sessions()
        token = store.create()
        store.delete(token)
        store.delete(token)
        self.assertEqual(store.items, {})
