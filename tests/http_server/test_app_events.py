"""Verify the stdout schema, backpressure and same-origin interaction path."""

import json
import os
import string
import unittest
from asyncio import CancelledError
from contextlib import redirect_stdout, suppress
from dataclasses import replace
from datetime import date, timedelta
from io import StringIO
from itertools import product
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from hypothesis import given
from hypothesis import strategies as st

from depositarai.api.retrieval.schemas import CatalogCondition, Conditions
from depositarai.api.shared.backend import BackendFailure
from depositarai.api.shared.schemas import Feedback
from depositarai.http_server import app_events
from depositarai.http_server.app_events import (
    AppEventSink,
    InteractionEvent,
    TurnEvent,
    configured_events,
    observe_turn,
    redact,
)
from depositarai.http_server.request_audit import (
    RequestAudit,
    adopt_authenticated_id,
    correlation_headers,
)
from depositarai.website_backend.app import create_app
from depositarai.website_backend.interactions import (
    AnswerFeedback,
    interaction_proofs,
    record_interaction,
)
from depositarai.website_backend.sessions import SessionError, Sessions
from depositarai.website_backend.upstream import Upstream
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import (
    KEY,
    ConversationHTTPFixture,
    report,
)
from tests.support.web_support import ORIGIN, SETTINGS, FakeUpstream

QUESTION = "  氣候資料  fixture@example.test  "
SESSION_ID = "a" * 64
REQUEST_ID = "b" * 32
EVENT = InteractionEvent(REQUEST_ID, SESSION_ID, 1, "helpful", None, None)


def records(stream):
    return [json.loads(line) for line in stream.getvalue().splitlines()]


# What people type or paste into a number: spaces, one of them full-width,
# and characters that nobody sees. A national ID can also have dashes.
SPACES = " \u00a0\u3000\u200b"
LETTER = st.sampled_from(string.ascii_letters)
EIGHT_DIGITS = st.integers(0, 10**8 - 1).map("{:08}".format) | st.dates(
    date(1900, 1, 1)
).map("{:%Y%m%d}".format)


def _id_number(second: str, separators: str):
    gap = st.text(separators, max_size=2)
    parts = LETTER, gap, st.sampled_from(second), gap, EIGHT_DIGITS
    return st.tuples(*parts).map("".join)


ID_NUMBERS = _id_number("1289", SPACES + "-–−") | _id_number(
    "ABCDabcd", SPACES
)
DAYS = [date(2024, 1, 1) + timedelta(day) for day in range(366)]
FULL_WIDTH = {code: code + 0xFEE0 for code in range(0x21, 0x7F)}
PROSE = st.text("請查證號在資料 ", max_size=5)


class TurnSignalTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_answered_session_accepts_its_feedback(self):
        store = Sessions()
        first, answer = await store.open(None)
        second, other = await store.open(None)
        answer.advance_turn()
        other.advance_turn()
        proof = interaction_proofs(answer, {})["answer"]
        feedback = AnswerFeedback(action="helpful", version=1, proof=proof)
        with self.assertRaises(SessionError):
            await record_interaction(
                None, store, second, None, feedback, REQUEST_ID
            )
        await record_interaction(
            None, store, first, None, feedback, REQUEST_ID
        )

    async def test_disconnect_after_headers_cancels_an_unfinished_reply(self):
        async def app(scope, receive, send):
            del scope
            await send({"type": "http.response.start", "status": 200})
            await receive()
            raise RuntimeError("disconnected")

        async def receive():
            return {"type": "http.disconnect"}

        async def send(message):
            pass

        scope = {"type": "http", "path": "/turn", "headers": []}
        with self.assertLogs("depositar.abuse", level="INFO") as logged:
            await RequestAudit(app, {}, None)(scope, receive, send)
        self.assertEqual(
            [json.loads(row.getMessage())["event"] for row in logged.records],
            ["cancel", "request"],
        )

    async def test_failure_after_headers_ends_the_body_once(self):
        sent = []

        async def send(message):
            sent.append(message)

        async def app(scope, receive, send):
            del scope, receive
            await send({"type": "http.response.start", "status": 200})
            await send(
                {
                    "type": "http.response.body",
                    "body": b"part",
                    "more_body": True,
                }
            )
            raise RuntimeError("interrupted")

        def failure(scope):
            self.fail("The response already started")

        scope = {"type": "http", "path": "/turn", "headers": []}
        with self.assertLogs("depositar.abuse", "WARNING") as logs:
            await RequestAudit(app, {}, failure)(scope, None, send)
        self.assertEqual(
            "RuntimeError", json.loads(logs.records[0].message)["exception"]
        )
        self.assertNotIn("interrupted", logs.output[0])
        self.assertEqual(
            [message["type"] for message in sent],
            [
                "http.response.start",
                "http.response.body",
                "http.response.body",
            ],
        )
        self.assertEqual(sent[-1], {"type": "http.response.body", "body": b""})

    async def signal(
        self, *, question, unsafe=False, trusted=True, status=200
    ):
        async def app(scope, receive, send):
            del receive
            if trusted:
                adopt_authenticated_id(scope)
            with observe_turn(
                AppEventSink("bff"), REQUEST_ID, question, require_session=True
            ) as turn:
                turn.session_id = SESSION_ID
                turn.http_status = 200
                turn.status = "rejected" if unsafe else "ok"
                turn.reason = "unsafe" if unsafe else "none"
            await send(
                {
                    "type": "http.response.start",
                    "status": status,
                    "headers": [],
                }
            )

        messages = []

        async def send(message):
            messages.append(message)

        headers = [
            (b"x-request-id", REQUEST_ID.encode()),
            (b"x-depositar-observe-turn", b"1"),
        ]
        scope = {"type": "http", "path": "/turn", "headers": headers}
        await RequestAudit(app, {}, None)(scope, None, send)
        self.assertEqual(correlation_headers(), {})
        return dict(messages[0]["headers"]).get(b"x-depositar-turn-signal")

    async def test_authenticated_signal_contains_only_equality_or_outcome(
        self,
    ):
        digest = await self.signal(question="Synthetic  Question")
        self.assertRegex(digest, rb"^[a-f0-9]{32}$")
        self.assertEqual(
            digest, await self.signal(question="synthetic question")
        )
        self.assertNotEqual(
            digest, await self.signal(question="another question")
        )
        self.assertEqual(
            await self.signal(question="synthetic question", unsafe=True),
            b"unsafe",
        )
        self.assertIsNone(
            await self.signal(question="synthetic", trusted=False)
        )
        self.assertIsNone(await self.signal(question="synthetic", status=503))


class BlockedStream(StringIO):
    def __init__(self):
        super().__init__()
        self.started = Event()
        self.release = Event()

    def write(self, value):
        self.started.set()
        if not self.release.wait(3):
            raise TimeoutError
        return super().write(value)


class AppEventTests(unittest.TestCase):
    def test_pasted_address_is_masked(self):
        address = QUESTION.split()[-1].replace("@", "\u200b@")
        pasted = "氣候資料 " + address.replace("example", "exam\u00adple")
        self.assertEqual(redact(pasted), "氣候資料 [EMAIL]")

    def test_feedback_only_names_a_previous_choice_on_replacement(self):
        self.assertNotIn("previous_action", EVENT.fields(False))
        changed = replace(EVENT, previous_action="not_helpful")
        self.assertEqual(
            changed.fields(False)["previous_action"], "not_helpful"
        )

    def test_an_off_topic_refusal_is_not_an_unsafe_turn(self):
        with (
            patch.object(app_events, "mark_turn_signal") as signal,
            observe_turn(
                None,
                REQUEST_ID,
                QUESTION,
                session_id=SESSION_ID,
                require_session=True,
            ) as event,
        ):
            event.status = "rejected"
            event.reason = "off_topic"
            event.http_status = 200
        signal.assert_called_once_with(QUESTION, unsafe=False)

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

    def test_feedback_upsert_is_scoped_to_the_turn_and_target(self):
        choices = {}
        helpful = Feedback(1, None, "helpful")
        self.assertIsNone(helpful.upsert(choices))
        self.assertEqual(helpful.upsert(choices), "helpful")
        self.assertIsNone(Feedback(2, None, "helpful").upsert(choices))
        self.assertIsNone(Feedback(1, 1, "not_relevant").upsert(choices))
        self.assertIsNone(Feedback(1, 2, "not_relevant").upsert(choices))
        changed = Feedback(1, None, "not_helpful")
        self.assertEqual(changed.upsert(choices), "helpful")
        self.assertEqual(
            choices,
            {
                "1:0": "not_helpful",
                "2:0": "helpful",
                "1:1": "not_relevant",
                "1:2": "not_relevant",
            },
        )

    def test_search_flag_comes_from_the_reply_even_without_cards(self):
        for question, status, search in (
            (QUESTION, "ok", True),
            (None, "ok", True),
            (QUESTION, "degraded", True),
            (QUESTION, "ok", False),
            (QUESTION, "unavailable", False),
        ):
            event = TurnEvent(REQUEST_ID, SESSION_ID, question)
            event.returned(
                SimpleNamespace(
                    status=status,
                    reason="none",
                    plan=None,
                    timing_ms={},
                    log_without_question=False,
                    warning_codes=[],
                    search=SimpleNamespace(
                        applied_conditions=None, cards=[], relevant_count=None
                    )
                    if search
                    else None,
                )
            )
            self.assertIs(event.fields(False)["has_search"], search)
            event.status = "cancelled"
            self.assertFalse(event.fields(False)["has_search"])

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

    def test_separated_contacts_and_public_numbers(self):
        for value, expected in (
            ("身分證 A1 2345 6789", "身分證 [TAIWAN_ID]"),
            ("Q8-1-2-3-4-5-6-7-8", "[TAIWAN_ID]"),
            ("AB 12-34 56-78", "[TAIWAN_ID]"),
            ("Tel 0912/000/000", "Tel [PHONE]"),
            ("(02)/0000/0000", "[PHONE]"),
            ("+886/912/000/000", "[PHONE]"),
        ):
            with self.subTest(value=value):
                self.assertEqual(redact(value), expected)
        for value in (
            "2024/01/01",
            "01/02/2024",
            "2023/12-2024/02",
            "2024-01-01",
            "2024-01-01T12:30:00Z",
            "dataset-1234567890",
            "map-Q8123456780",
            "23.456789, 121.234567",
            "NT$1,234,567",
            "in 20240101",
            "v1.2.3",
            "version 2024/01/02",
        ):
            with self.subTest(value=value):
                self.assertEqual(redact(value), value)

    def test_masked_patterns_and_plain_dates(self):
        cases = (
            ("測試ｆｉｘｔｕｒｅ＠example.test地址", "測試[EMAIL]地址"),
            ("身分證ａ１２３４５６７８９。", "身分證[TAIWAN_ID]。"),
            ("手機0912-000-000。", "手機[PHONE]。"),
            ("電話（０２） 0000-0000", "電話[PHONE]"),
            ("備用 +886 (0) 912 000 000", "備用 [PHONE]"),
            ("海外 +1 (202) 555-0100", "海外 [PHONE]"),
            ("馬祖 0836-00000", "馬祖 [PHONE]"),
            ("免付費 0809-000-000", "免付費 [PHONE]"),
            ("馬祖 (0836)00000", "馬祖 [PHONE]"),
            ("免付費 (0809) 000-000", "免付費 [PHONE]"),
            ("手機 (0912) 000-000", "手機 [PHONE]"),
            # The privacy page warns of a number without its area code.
            ("電話 0000-0000", "電話 0000-0000"),
            ("2024-05-06 CSV", "2024-05-06 CSV"),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(redact(value), expected)

    def test_all_contacts_disappear_even_when_matches_overlap(self):
        values = (
            "a@例子.台灣",
            "b@example.test",
            "ｃ＠例子。台灣",
            "Q8 12345678",
            "X B12345678",
            "Q-812345678",
            "0912–000–000",
            "0912−000−000",
            "0912—000—000",
            "Q812345678@example.test",
            "0912-000-000@例子.台灣",
        )
        masked = redact("、".join(values))
        for value in values:
            self.assertNotIn(value, masked)
        self.assertEqual(
            masked.split("、"),
            ["[EMAIL]"] * 3
            + ["[TAIWAN_ID]"] * 3
            + ["[PHONE]"] * 3
            + ["[EMAIL]"] * 2,
        )

    def test_dates_coordinates_and_codes_outside_id_shapes(self):
        text = (
            "2024-05-06 2024/05/06 20240506 25.0330, 121.5654 "
            "24.123456, 120.123456 測站 Q712345678 AB1234567 "
            "dataset-AB123456789 12345678-1234-4321-abcd-123456789012 "
            "2024-02-29 2023–2024 23.456789, 121.234567"
        )
        self.assertEqual(redact(text), text)
        for phrase in (
            "air quality from 20240101 to 20241231 CSV",
            "rainfall in 20240101",
            "A 20240229",
            "2024-01-01 20241231",
        ):
            self.assertEqual(redact(phrase), phrase)
        for number in ("AB20240229", "AB 20240229", "AB20240230"):
            self.assertEqual(redact(number), "[TAIWAN_ID]")
        self.assertEqual(redact("測站 AB12345678"), "測站 [TAIWAN_ID]")

    @given(before=PROSE, number=ID_NUMBERS, after=PROSE, wide=st.booleans())
    def test_no_id_number_survives_in_a_sentence(
        self, before, number, after, wide
    ):
        """In every form that people type, also with a mistyped check digit."""
        if wide:
            number = number.translate(FULL_WIDTH)
        self.assertEqual(
            f"{before}[TAIWAN_ID]{after}", redact(before + number + after)
        )

    def test_every_id_number_is_masked_and_every_date_stays(self):
        prefixes = [a + b for a in string.ascii_uppercase for b in "1289ABCD"]
        masked = ["[TAIWAN_ID]"] * len(prefixes)
        for day in DAYS:
            digits = f"{day:%Y%m%d}"
            numbers = "、".join(prefix + digits for prefix in prefixes)
            self.assertEqual(redact(numbers).split("、"), masked, day)
            dates = f"{digits} {day} {day:%Y/%m/%d}"
            self.assertEqual(redact(dates), dates)

    def test_a_period_after_a_station_code_stays(self):
        for period in ("2024-01-01", "2024 01 01", "2019-2020", "2019 2020"):
            for code in ("A1", "Q1", "測站 b2", "T1-"):
                text = f"{code} {period} 水溫"
                self.assertEqual(redact(text), text)
        for number in ("A1 2345 6789", "A1 2020 6789", "A-1-2024-1111"):
            self.assertEqual(redact(number), "[TAIWAN_ID]")

    def test_every_phone_number_is_masked_after_a_date(self):
        phones = (
            "0912-000-000",
            "0912 000 000",
            "0912.000.000",
            "049-000-0000",
            "0800-000-000",
            "202-555-0100",
        )
        for day, style, phone in product(
            DAYS, ("%Y-%m-%d ", "%Y/%m/%d ", "%Y-%m ", "%m/%d "), phones
        ):
            text = f"{day:{style}}{phone}"
            before, mask, after = redact(text).partition("[PHONE]")
            # The mask may cover the day, but no digit of the number stays.
            self.assertEqual((mask, after), ("[PHONE]", ""), text)
            self.assertTrue(f"{day:{style}}".startswith(before), text)
        self.assertEqual(redact("+81 3 0000 0000 0912-000-000"), "[PHONE]")

    def test_residence_numbers_use_the_same_boundaries_as_national_ids(self):
        for number in (
            "Q812345678",
            "Q820240101",
            "z900012345",
            "XB12345678",
            "yd00012345",
        ):
            with self.subTest(number=number):
                self.assertEqual(
                    redact(f"查{number}資料"), "查[TAIWAN_ID]資料"
                )
                for code in (f"X{number}", f"{number}7", f"{number}a"):
                    self.assertEqual(redact(code), code)
        self.assertEqual(
            redact("ｑ８１２３４５６７８、Ｘｂ１２３４５６７８"),
            "[TAIWAN_ID]、[TAIWAN_ID]",
        )
        for code in (
            "測站 Q712345678",
            "網格 XB1234567",
            "圖幅 XB-12345678",
            "資料集 map-Q8123456780",
        ):
            self.assertEqual(redact(code), code)

    def test_residence_numbers_in_questions_and_filters(self):
        question = "查Q812345678的資料"
        event = TurnEvent(
            REQUEST_ID, SESSION_ID, question, log_without_question=False
        )
        event.applied_conditions = Conditions.model_construct(
            publisher=CatalogCondition.model_construct(include=["XB12345678"])
        )
        event.dataset_ids = ["XB12345678"]
        for keep_raw in (False, True):
            row = event.fields(keep_raw)
            self.assertEqual(row["question_analysis"], "查[TAIWAN_ID]的資料")
            self.assertEqual(
                row["applied_conditions"]["publisher"]["include"],
                ["[TAIWAN_ID]"],
            )
            self.assertEqual(row["dataset_ids"], ["XB12345678"])
            self.assertEqual(
                row.get("question_raw"), question if keep_raw else None
            )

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

    def test_writer_backpressure_drops_without_waiting(self):
        output = BlockedStream()
        sink = AppEventSink("bff", capacity=2, stream=output)
        with sink.running():
            sink.submit(EVENT)
            try:
                self.assertTrue(output.started.wait(1))
                for _ in range(7):
                    sink.submit(EVENT)
                self.assertEqual(sink.queue.qsize(), 2)
                self.assertEqual(sink.dropped, 5)
                self.assertFalse(output.release.is_set())
            finally:
                output.release.set()
        rows = records(output)
        self.assertEqual(sum(row["event"] == "feedback" for row in rows), 3)
        drop = [row for row in rows if row["event"] == "app_event_drops"][-1]
        self.assertEqual(drop["app_events_dropped_total"], 5)
        self.assertEqual(drop["queue_drops_total"], 5)

    def test_write_failures_count_toward_drops(self):
        output = StringIO()
        write = output.write

        def fail_event(value):
            if json.loads(value)["event"] == "feedback":
                raise OSError("synthetic stream failure")
            return write(value)

        with patch.object(output, "write", fail_event):
            sink = AppEventSink("bff", stream=output)
            with sink.running():
                sink.submit(EVENT)
        (drop,) = records(output)
        self.assertEqual(drop["app_events_dropped_total"], 1)
        self.assertEqual(drop["write_failures_total"], 1)

    def test_failed_drop_report_is_retried_on_shutdown(self):
        output = StringIO()
        write = output.write
        attempts = []

        def fail_once(value):
            if json.loads(value)["event"] != "app_event_drops":
                return write(value)
            attempts.append(value)
            if len(attempts) == 1:
                raise OSError("stream unavailable")
            return write(value)

        sink = AppEventSink("bff", capacity=1, stream=output)
        sink.submit(EVENT)
        sink.submit(EVENT)
        # Drain the closed queue directly. The first report follows the
        # event, and only shutdown can trigger the second one.
        sink.queue.shutdown()
        with patch.object(output, "write", fail_once):
            sink._drain()
        self.assertEqual(len(attempts), 2)
        _, drop = records(output)
        self.assertEqual(drop["queue_drops_total"], 1)
        self.assertEqual(drop["write_failures_total"], 0)

    def test_disable_and_raw_switches(self):
        with patch.dict(
            os.environ,
            {
                "DEPOSITAR_APP_EVENTS": "1",
                "DEPOSITAR_APP_EVENTS_RAW_TEXT": "1",
            },
        ):
            self.assertTrue(configured_events("api").keep_raw)
        with patch.dict(os.environ, {"DEPOSITAR_APP_EVENTS": "0"}):
            self.assertIsNone(configured_events("api"))
        with patch.dict(os.environ, {"DEPOSITAR_APP_EVENTS_RAW_TEXT": "yes"}):
            with self.assertRaises(ValueError):
                configured_events("api")


class FixtureUpstream(Upstream):
    """Send website server calls and their IDs through the private API."""

    def __init__(self, settings, api):
        super().__init__(settings)
        self.api = api

    async def _version(self):
        response = self.api.get(
            "/v1/version", headers={"Authorization": "Bearer " + KEY}
        )
        return response.raise_for_status().json()

    async def _post(
        self, path, payload, model, _limit, _deadline, *, admission=None
    ):
        response = self.api.post(
            path,
            json=payload,
            headers={
                **(admission or {}),
                **correlation_headers(),
                "Authorization": "Bearer " + KEY,
            },
        )
        return model.model_validate_json(response.raise_for_status().content)


class EventHTTPTests(unittest.TestCase):
    def test_oversize_before_django(self):
        import asyncio

        import httpx

        async def post():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app),
                base_url="http://testserver",
            ) as client:
                return await client.post(
                    "/api/turn",
                    headers={"Origin": ORIGIN},
                    json={"query": "private" * 1000},
                )

        sink = AppEventSink("bff", keep_raw=True)
        with patch(
            "depositarai.website_backend.app.configured_events",
            return_value=sink,
        ):
            app = create_app(SETTINGS, FakeUpstream())
            reply = asyncio.run(post())
            self.assertEqual(reply.status_code, 413)
            _, event = sink.queue.get_nowait()
            row = event.fields(True)
            self.assertEqual(row["request_id"], reply.headers["X-Request-ID"])
            self.assertEqual(row["reason"], "body_limit")
            self.assertNotIn("private", str(row))

    def test_refusals_have_a_reason_but_no_words_even_with_raw_logging(self):
        output = StringIO()
        with (
            redirect_stdout(output),
            patch.dict(
                os.environ,
                {
                    "DEPOSITAR_APP_EVENTS": "1",
                    "DEPOSITAR_APP_EVENTS_RAW_TEXT": "1",
                },
            ),
        ):
            api = ConversationHTTPFixture(self)
            settings = replace(SETTINGS, key_file=api.key_file)
            expected = []
            with ASGITestClient(
                create_app(settings, FakeUpstream())
            ) as website:
                for client, path, headers in (
                    (website, "/api/turn", {"Origin": ORIGIN}),
                    (api.client, "/v1/turn", api.headers),
                ):
                    for query, status, reason in (
                        ("private\u202e", 422, "query invisible characters"),
                        ("private" * 3000, 413, "body_limit"),
                    ):
                        reply = client.post(
                            path,
                            json={"query": query, "version": 0},
                            headers=headers,
                        )
                        self.assertEqual(reply.status_code, status)
                        expected.append(
                            (reply.headers["X-Request-ID"], reason)
                        )
                # Their conversation is gone, or never was.
                for token, fields, status, reason in (
                    ("x" * 43, {}, 410, "session_expired"),
                    ("", {}, 401, "session_required"),
                    ("x" * 43, {"timezone": "x"}, 422, "invalid_timezone"),
                ):
                    reply = website.post(
                        "/api/turn",
                        json={"query": "private", "version": 1, **fields},
                        headers={
                            "Origin": ORIGIN,
                            "Authorization": "Bearer " + token,
                        },
                    )
                    self.assertEqual(reply.status_code, status)
                    self.assertEqual(reply.json()["error"]["code"], reason)
                    expected.append((reply.headers["X-Request-ID"], reason))
            api.client.close()
        self.assertNotIn("private", output.getvalue())
        # The website and the API each write their own records.
        self.assertCountEqual(
            [(row["request_id"], row["reason"]) for row in records(output)],
            expected,
        )
        self.assertTrue(
            all(row["event"] == "turn_refused" for row in records(output))
        )

    def exercise(self, enabled):
        output = StringIO()
        with (
            redirect_stdout(output),
            patch.dict(
                os.environ,
                {
                    "DEPOSITAR_APP_EVENTS": enabled,
                    "DEPOSITAR_APP_EVENTS_RAW_TEXT": "0",
                },
            ),
        ):
            api = ConversationHTTPFixture(self)
            settings = replace(SETTINGS, key_file=api.key_file)
            with ASGITestClient(
                create_app(settings, FixtureUpstream(settings, api.client))
            ) as website:
                request_id, probe_request_id, session_token = self.interact(
                    website
                )
            api.client.close()
        self.assertNotIn(session_token, output.getvalue())
        return records(output), request_id, probe_request_id

    def interact(self, website):
        origin = {"Origin": ORIGIN}
        opened = website.post("/api/session", json={}, headers=origin)
        session_token = opened.json()["token"]
        headers = {**origin, "Authorization": "Bearer " + session_token}
        first = website.post(
            "/api/turn",
            json={"query": QUESTION, "version": 0},
            headers={**headers, "X-Search-Turn": "0:" + "e" * 32},
        ).raise_for_status()
        reply = first.json()
        card = {
            "dataset_id": reply["result"]["search"]["cards"][0]["dataset_id"],
            "rank": 1,
            "proof": reply["interaction"]["cards"][0],
        }
        recovery = website.get(
            "/api/session",
            headers={**headers, "X-Search-Turn": "0:" + "e" * 32},
        )
        self.assertEqual(recovery.json()["interaction"], reply["interaction"])

        def send(action, fields):
            return website.post(
                "/api/interactions",
                json={"action": action, "version": reply["version"], **fields},
                headers=headers,
            )

        probe = send(
            "smoke_route_probe", {"proof": reply["interaction"]["answer"]}
        )
        self.assertEqual(probe.status_code, 422)
        self.assertEqual(probe.json(), {"error": {"code": "invalid_request"}})
        website.post(
            "/api/turn",
            json={"query": "氣候資料", "version": 1},
            headers=headers,
        ).raise_for_status()

        self.check_feedback(send, card, reply["interaction"]["answer"])
        return (
            first.headers["X-Request-ID"],
            probe.headers["X-Request-ID"],
            session_token,
        )

    def check_feedback(self, send, card, proof):
        click = send("result_click", card)
        self.assertEqual(click.status_code, 204)
        self.assertEqual(click.content, b"")
        self.assertEqual(
            send("result_click", {**card, "rank": 2}).status_code, 422
        )
        for action, target in (
            ("not_relevant", card),
            ("not_relevant", card),
            ("helpful", {"proof": proof}),
            ("helpful", {"proof": proof}),
            ("not_helpful", {"proof": proof}),
            ("not_helpful", {"proof": proof}),
            ("result_click", card),
        ):
            self.assertEqual(send(action, target).status_code, 204)
        self.assertEqual(
            send("not_helpful", {"proof": card["proof"]}).status_code, 422
        )

    def test_website_turns_and_interactions_join_the_private_api(self):
        rows, request_id, probe_request_id = self.exercise("1")
        self.assertNotIn(probe_request_id, {row["request_id"] for row in rows})
        first = {
            row["source"]: row
            for row in rows
            if row["event"] == "turn" and row["request_id"] == request_id
        }
        self.assertEqual(set(first), {"api", "bff"})
        api, website = first["api"], first["bff"]
        self.assertEqual(api["session_id"], website["session_id"])
        self.assertEqual(api["dataset_ids"], website["dataset_ids"])
        self.assertEqual(website["question_analysis"], "  氣候資料  [EMAIL]  ")
        self.assertEqual(website["turn_version"], 1)
        interactions = [row for row in rows if row["event"] != "turn"]
        self.assertEqual(
            [row["action"] for row in interactions],
            [
                "result_click",
                "not_relevant",
                "helpful",
                "not_helpful",
                "result_click",
            ],
        )
        for row in interactions:
            self.assertEqual(row["source"], "bff")
            self.assertEqual(row["session_id"], website["session_id"])
            self.assertEqual(row["turn_version"], 1)
            self.assertNotEqual(row["request_id"], request_id)
        click, _, answer, replacement, _ = interactions
        self.assertEqual(click["dataset_id"], website["dataset_ids"][0])
        self.assertEqual(click["rank"], 1)
        self.assertIsNone(answer["dataset_id"])
        self.assertIsNone(answer["rank"])
        self.assertNotIn("previous_action", answer)
        self.assertEqual(replacement["previous_action"], "helpful")

    def test_both_turn_lines_tell_an_empty_list_from_a_failed_part(self):
        empty = report("氣候", count=0)
        for case, broken, warnings in (
            ("nothing found", {"retrieval": empty}, []),
            (
                "no search by meaning",
                {"retrieval": {**empty, "vector_fallback": True}},
                ["vector_recall_unavailable"],
            ),
            ("no reranker", {"fail": "rerank"}, ["rerank_unavailable"]),
            (
                "no translation",
                {"fail": "conversation_translate"},
                ["translation_unavailable"],
            ),
        ):
            with self.subTest(case):
                api, website = self.turn_lines("找氣候資料", **broken)
                self.assertEqual(
                    [warnings] * 2, [api["warnings"], website["warnings"]]
                )
                self.assertTrue(api["has_search"] and website["has_search"])
        for line in self.turn_lines("找氣候資料，不要宜蘭"):
            self.assertEqual(["place_exclusion_unapplied"], line["warnings"])

    def test_the_turn_line_of_the_api_says_where_a_search_stopped(self):
        plain = "BackendFailure"
        for broken, status, stage, cause in (
            ({"plan": BackendFailure("private")}, "degraded", None, plain),
            ({"fail": "retrieve"}, "error", "retrieval_unavailable", None),
        ):
            with self.subTest(broken):
                api, website = self.turn_lines("找氣候資料", **broken)
                self.assertEqual((stage, cause), (api["stage"], api["cause"]))
                self.assertEqual(status, website["status"])
                self.assertEqual({None}, {website["stage"], website["cause"]})

    def turn_lines(self, query, **broken):
        """Search once, and return the lines of the API and the website."""
        output = StringIO()
        with (
            redirect_stdout(output),
            patch.dict(os.environ, {"DEPOSITAR_APP_EVENTS": "1"}),
        ):
            api = ConversationHTTPFixture(self)
            for name, value in broken.items():
                setattr(api.backend, name, value)
            settings = replace(SETTINGS, key_file=api.key_file)
            with ASGITestClient(
                create_app(settings, FixtureUpstream(settings, api.client))
            ) as website:
                origin = {"Origin": ORIGIN}
                opened = website.post("/api/session", json={}, headers=origin)
                token = opened.json()["token"]
                website.post(
                    "/api/turn",
                    json={"query": query, "version": 0},
                    headers={**origin, "Authorization": "Bearer " + token},
                )
            api.client.close()
        return sorted(records(output), key=lambda row: row["source"])

    def test_events_disabled_still_accepts_search_and_feedback(self):
        rows, _, _ = self.exercise("0")
        self.assertEqual(rows, [])
