"""Check turn fields, private outcomes and session deletion."""

import json
import unittest
from asyncio import CancelledError
from contextlib import suppress
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.retrieval.schemas import CatalogCondition, Conditions
from depositarai.http_server import app_events
from depositarai.http_server.app_events import (
    AppEventSink,
    TurnEvent,
    observe_turn,
)

from .fixtures import QUESTION, REQUEST_ID, SESSION_ID, records


class AppEventTests(unittest.TestCase):
    def test_session_filter_selects_summary_lines_for_deletion(self):
        output = StringIO()
        sink = AppEventSink("bff", stream=output)
        with sink.running():
            sink.submit(TurnEvent(REQUEST_ID, SESSION_ID, QUESTION))
            for session in (SESSION_ID, "c" * 64):
                sink.submit(app_events.OverviewEvent("d" * 32, session, 1))
            sink.queue.join()
        search, summary, other = output.getvalue().splitlines()
        session_id = json.loads(search)["session_id"]
        self.assertTrue(session_id)
        self.assertIn(session_id, summary)
        self.assertNotIn(session_id, other)

    def test_answers_without_a_search_keep_their_own_scope_outcome(self):
        for reason in ("catalog_metadata", "agent_answer", "catalog_count"):
            event = TurnEvent(
                REQUEST_ID, SESSION_ID, QUESTION, status="ok", reason=reason
            )
            with self.subTest(reason=reason):
                self.assertEqual(event.fields(False)["scope_outcome"], reason)

    def test_private_turns_hide_text_even_with_raw_logging_on(self):
        output = StringIO()
        sink = AppEventSink("bff", keep_raw=True, stream=output)
        with sink.running():
            with observe_turn(
                sink, REQUEST_ID, QUESTION, require_session=True
            ) as missing:
                missing.http_status = 401
            with observe_turn(
                sink,
                REQUEST_ID,
                QUESTION,
                session_id=SESSION_ID,
                require_session=True,
            ) as event:
                event.returned(
                    SimpleNamespace(
                        status="rejected",
                        reason="off_topic",
                        plan=None,
                        search=None,
                        timing_ms={},
                        log_without_question=True,
                        warning_codes=[],
                    )
                )
                event.applied_conditions = Conditions.model_construct(
                    publisher=CatalogCondition.model_construct(
                        include=["private publisher"]
                    )
                )
                event.http_status = 200
        (row,) = records(output)
        self.assertEqual(row["event"], "turn")
        self.assertEqual(row["status"], "rejected")
        self.assertEqual(row["scope_outcome"], "out_of_scope")
        self.assertIsNone(row["question_analysis"])
        self.assertIsNone(row["question_raw"])
        self.assertIsNone(row["applied_conditions"])

    def test_cancelled_turn_has_no_http_response_status(self):
        output = StringIO()
        sink = AppEventSink("api", stream=output)
        with sink.running(), self.assertRaises(CancelledError):
            with observe_turn(sink, REQUEST_ID, QUESTION):
                raise CancelledError
        (row,) = records(output)
        self.assertEqual(row["status"], "cancelled")
        self.assertIsNone(row["http_status"])
        self.assertIsNone(row["question_analysis"])

    def test_a_message_of_distress_is_neither_written_nor_counted(self):
        result = SimpleNamespace(
            status="rejected",
            reason="distress",
            plan=None,
            search=None,
            timing_ms={},
            log_without_question=True,
            warning_codes=[],
        )
        for require_session in (False, True):
            for error in (None, RuntimeError, CancelledError):
                sink = AppEventSink("api")
                with (
                    self.subTest(website=require_session, error=error),
                    patch.object(app_events, "mark_turn_signal") as signal,
                    suppress(RuntimeError, CancelledError),
                    observe_turn(
                        sink,
                        REQUEST_ID,
                        QUESTION,
                        session_id=SESSION_ID,
                        require_session=require_session,
                    ) as event,
                ):
                    event.returned(result)
                    event.http_status = 200
                    if error is not None:
                        # The website names its own error after a failure.
                        event.reason = "session_expired"
                        raise error
                self.assertTrue(sink.queue.empty())
                signal.assert_not_called()

    def test_versioned_turn_schema_and_optional_raw_field(self):
        event = TurnEvent(REQUEST_ID, SESSION_ID, QUESTION)
        event.http_status = 200
        event.returned(
            SimpleNamespace(
                status="ok",
                reason="none",
                plan=SimpleNamespace(action="refine", reason="none"),
                search=SimpleNamespace(
                    applied_conditions=Conditions.model_construct(
                        publisher=CatalogCondition.model_construct(
                            include=["fixture@example.test"]
                        )
                    ),
                    cards=[
                        SimpleNamespace(dataset_id="fixture-b"),
                        SimpleNamespace(dataset_id="fixture-a"),
                    ],
                    relevant_count=1,
                ),
                timing_ms={"total": 12.5},
                log_without_question=False,
                warning_codes=["rerank_busy"],
            )
        )
        for keep_raw in (False, True):
            with self.subTest(keep_raw=keep_raw):
                output = StringIO()
                sink = AppEventSink("api", keep_raw=keep_raw, stream=output)
                with sink.running():
                    sink.submit(event)
                (row,) = records(output)
                self.assertEqual(row["schema_version"], 1)
                self.assertEqual(row["source"], "api")
                self.assertEqual(row["event"], "turn")
                self.assertTrue(row["timestamp"].endswith("+00:00"))
                self.assertEqual(row["request_id"], REQUEST_ID)
                self.assertEqual(row["session_id"], SESSION_ID)
                self.assertEqual(row["input_kind"], "text")
                self.assertEqual(row["http_status"], 200)
                self.assertEqual(row["timing_ms"], {"total": 12.5})
                self.assertEqual(row["status"], "ok")
                self.assertEqual(row["scope_outcome"], "search")
                self.assertEqual(row["plan_action"], "refine")
                self.assertEqual(row["warnings"], ["rerank_busy"])
                self.assertEqual(
                    row["question_analysis"], "  氣候資料  [EMAIL]  "
                )
                self.assertEqual(
                    row["dataset_ids"], ["fixture-b", "fixture-a"]
                )
                self.assertEqual(row["relevant_count"], 1)
                self.assertEqual(
                    row["applied_conditions"]["publisher"]["include"],
                    ["[EMAIL]"],
                )
                if keep_raw:
                    self.assertEqual(row["question_raw"], QUESTION)
                else:
                    self.assertNotIn("question_raw", row)
                    self.assertNotIn("fixture@example.test", output.getvalue())
