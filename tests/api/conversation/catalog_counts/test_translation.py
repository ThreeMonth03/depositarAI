"""Check bilingual matches, translation reuse and failed model calls."""

import asyncio
import json
import time
from dataclasses import replace
from unittest.mock import patch

import pytest

from depositarai.api.conversation import translation
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.execute.search import TRANSLATION_DEADLINE_S
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.admission import (
    Busy,
    FairQueue,
    ScoreCacheSessionKey,
)
from depositarai.api.shared.stages import capture_stages
from tests.api.conversation.fixtures.catalog_counts import (
    BROWSE,
    CatalogCase,
    answer,
)
from tests.support.answer_model import answering


def test_a_string_is_not_a_list_of_translations():
    with pytest.raises(translation.TranslationReplyError):
        translation.checked_english({"topic_en": "rain"})


class CatalogQuestions(CatalogCase):
    def test_both_languages_count_each_dataset_once(self):
        for doc, title, notes in zip(
            self.bundle.documents,
            (
                "每日空氣品質監測",
                "Report",
                "Air quality",
                "air quality2",
                "Smog",
            ),
            ("", "每日AIR QUALITY指標", "空氣品質", "badAir quality2", ""),
            strict=True,
        ):
            doc.update(title=title, notes=notes)
        self.backend.translation = {"topic_zh": "空氣品質"}
        self.backend.english = {"topic_en": ["air quality", "smog"]}
        self.backend.plan = {"kind": "count", "topic": "air quality"}
        english = self.run_turn(
            query="How many datasets are about air quality?"
        )
        self.assertEqual(
            "3 datasets match: title and description together contain both "
            "“air” and “quality” or, in Chinese, “空氣品質”.",
            answer(english),
        )
        self.backend.plan = {"kind": "count", "topic": "空氣品質資料集"}
        chinese = self.run_turn(query="空氣品質資料集有幾筆？")
        self.assertEqual(
            "有 3 筆資料集符合：標題和描述合起來包含「空氣品質」，"
            "或英文「air」和「quality」。",
            answer(chinese),
        )
        self.assertEqual(
            ("conversation_translate", {"topic": "空氣品質"}, 15),
            self.backend.calls[-1],
        )

    def test_han_translation_can_touch_letters_on_both_sides(self):
        self.bundle.documents[0].update(title="A空氣品質B", notes="")
        self.backend.translation = {"topic_zh": "空氣品質"}
        result = self.ask(
            "How many air quality datasets?", topic="air quality"
        )
        self.assertIn("1 dataset matches:", answer(result))

    def test_translation_respects_conditions_and_unknowns(self):
        for doc in self.bundle.documents:
            doc.update(title="空氣品質", notes="")
        self.bundle.documents[1]["notes"] = "air quality"
        self.rows[1]["resource_declared_formats"] = [""]
        self.backend.translation = {"topic_zh": "空氣品質"}
        reply = self.ask(
            "How many air quality datasets have CSV files?",
            topic="air quality",
            roles={"CSV": "include"},
        )
        self.assertIn("1 dataset matches:", answer(reply))
        self.assertIn(
            "“air” and “quality” or, in Chinese, “空氣品質”, format CSV.",
            answer(reply),
        )
        self.assertIn("1 more can’t be checked", answer(reply))

    def test_zero_in_page_language_names_both_forms(self):
        self.backend.translation = {"topic_zh": "空氣品質"}
        result = self.ask(
            "How many air quality datasets?",
            topic="air quality",
            locale="zh-TW",
        )
        self.assertEqual(
            "沒有資料集符合：標題和描述合起來包含「air」和「quality」，"
            "或中文「空氣品質」。",
            answer(result),
        )

    def repeat_with_warm_cache(self, query, role, prior):
        topic = "coral reef survey"
        self.backend.translation = {"topic_zh": "珊瑚礁調查"}
        self.backend.plan = {"kind": "refine", "roles": {"1": role}}
        for key, order in (("a", (False, True)), ("b", (True, False))):
            session = ScoreCacheSessionKey(
                key, int(time.time() * 1000) + 60_000
            )
            for index, held in enumerate(order * 2):
                with self.subTest(key=key, query=query, held=held):
                    self.backend.calls.clear()
                    reply = self.run_turn(
                        query=query,
                        state={"topic": topic, **(prior if held else {})},
                        session=session,
                    )
                    self.assertEqual("ok", reply.status)
                    self.assertEqual(
                        "珊瑚礁調查", reply.retrieval_text.query_zh
                    )
                    self.assertEqual(
                        index == 0, "conversation_translate" in reply.timing_ms
                    )
                yield held, reply.state

    def test_csv_only_replaces_pdf_even_with_a_cached_topic(self):
        prior = {"formats": {"include": ["PDF"]}}
        for held, state in self.repeat_with_warm_cache(
            "CSV only", "only", prior
        ):
            self.assertEqual(["CSV"], state.formats.include)
            self.assertEqual([], state.formats.exclude)
            (plan,) = [
                json.loads(p["message"])
                for op, p, _ in self.backend.calls
                if op == "conversation_plan"
            ]
            roles = plan["conditions"]["1"]["roles"]
            expected = "also" if held else "include"
            self.assertEqual({expected}, set(roles) & {"also", "include"})

    def test_since_2020_keeps_only_the_end_in_force(self):
        prior = {"time": {"start": "2015", "end": "2023"}}
        for held, state in self.repeat_with_warm_cache(
            "since 2020", "from", prior
        ):
            self.assertEqual("2020", state.time.start)
            self.assertEqual("2023" if held else None, state.time.end)

    def test_count_reuses_search_translation_only_in_its_session(self):
        session = ScoreCacheSessionKey(
            "first", int(time.time() * 1000) + 60_000
        )
        self.backend.translation = {"topic_zh": "空氣品質"}
        self.backend.plan = {"kind": "new_search", "topic": "air quality"}
        search = self.run_turn(query="Find air quality", session=session)
        self.assertEqual("空氣品質", search.retrieval_text.query_zh)
        self.backend.translation = {"topic_zh": "空氣污染"}
        self.backend.plan = {"kind": "count", "topic": "Air quality"}
        result = self.run_turn(
            query="How many Air quality datasets?", session=session
        )
        self.assertIn(
            "“Air” and “quality” or, in Chinese, “空氣品質”", answer(result)
        )
        self.assertNotIn("conversation_translate", result.timing_ms)
        other = self.run_turn(
            query="How many Air quality datasets?",
            session=replace(session, key="second"),
        )
        self.assertIn(
            "“Air” and “quality” or, in Chinese, “空氣污染”", answer(other)
        )
        self.assertIn("conversation_translate", other.timing_ms)

    def test_translation_failures_count_original_and_retry(self):
        self.bundle.documents[0].update(title="Air quality", notes="")
        self.bundle.documents[1].update(title="空氣品質", notes="")
        session = ScoreCacheSessionKey(
            "first", int(time.time() * 1000) + 60_000
        )
        call = self.backend.call

        async def late(operation, payload, timeout):
            if operation == "conversation_translate":
                raise TimeoutError
            return await call(operation, payload, timeout)

        self.backend.plan = {"kind": "count", "topic": "air quality"}
        self.backend.translation = {"topic_zh": "空氣品質"}
        query = "How many air quality datasets?"
        with patch.object(self.backend, "call", late):
            result = self.run_turn(query=query, session=session)
        self.assertEqual(
            "1 dataset matches: title and description together contain "
            "both “air” and “quality”. Your words couldn't be translated "
            "this time, so only they were counted.",
            answer(result),
        )
        self.backend.fail = "conversation_translate"
        self.assertEqual(
            answer(result), answer(self.ask(query, topic="air quality"))
        )
        self.backend.fail = None
        retry = self.run_turn(query=query, session=session)
        self.assertIn("2 datasets match:", answer(retry))
        self.assertIn("“空氣品質”", answer(retry))

    def test_failed_translation_marks_a_zero_count_in_the_page_language(self):
        self.backend.fail = "conversation_translate"
        for locale, text in (
            ("en", "so only they were counted."),
            ("zh-TW", "這次無法翻譯，只計算你寫的詞。"),
        ):
            reply = self.ask(
                "How many air quality datasets?",
                topic="air quality",
                locale=locale,
            )
            self.assertEqual("ok", reply.status)
            self.assertTrue(answer(reply).endswith(text))
            self.assertIn(
                "No dataset matches" if locale == "en" else "沒有資料集符合",
                answer(reply),
            )

    def test_bad_primary_cannot_promote_a_further_word(self):
        self.backend.english = {"topic_en": ["unknown", "air quality"]}
        reply = self.ask("空氣品質有幾筆資料集？", topic="空氣品質")
        self.assertEqual(
            "沒有資料集符合：標題或描述包含「空氣品質」。", answer(reply)
        )

    def test_count_records_the_answer_model_call(self):
        call = self.backend.call

        async def worker(operation, payload, timeout):
            if operation == "conversation_translate":
                self.assertEqual(TRANSLATION_DEADLINE_S, timeout)
                self.backend.record(operation, payload, timeout)
                return translation.generate(payload)
            return await call(operation, payload, timeout)

        with (
            patch.object(self.backend, "call", worker),
            capture_stages(True, metrics=True) as trace,
            answering('{"topic_zh":"空氣品質"}', eval_count=19),
        ):
            result = self.ask(
                "How many air quality datasets?", topic="air quality"
            )
        self.assertIn("conversation_translate", result.timing_ms)
        calls = trace.turn_data()["model_calls"]["conversation_translate"]
        self.assertEqual([19], [entry["eval_count"] for entry in calls])
        self.assertIn(
            "“air” and “quality” or, in Chinese, “空氣品質”", answer(result)
        )

    def test_cancelled_translation_releases_the_turn_without_counting(self):
        self.backend.plan = {"kind": "count", "topic": "air quality"}
        request = TurnRequest(query="How many air quality datasets?")
        entered = asyncio.Event()
        call = self.backend.call

        async def pause(operation, payload, timeout):
            if operation == "conversation_translate":
                entered.set()
                await asyncio.Future()
            return await call(operation, payload, timeout)

        async def cancel():
            task = asyncio.create_task(self.engine.turn(request, "test"))
            await asyncio.wait(
                {task, asyncio.create_task(entered.wait())},
                return_when=asyncio.FIRST_COMPLETED,
            )
            self.assertTrue(entered.is_set())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        with (
            patch.object(self.backend, "call", pause),
            patch(f"{BROWSE}.sealed_bundle") as read,
        ):
            asyncio.run(cancel())
        read.assert_not_called()
        self.assertEqual(0, self.engine.slots.used)

    def test_full_line_and_literal_site_skip_count_translation(self):
        request = TurnRequest(query="How many air quality datasets?")
        self.backend.plan = {"kind": "count", "topic": "air quality"}
        self.engine.slots = FairQueue(waiting=0)

        async def full():
            async with self.engine.slots.claim("holder"):
                return await self.engine.turn(request, "test", "guest")

        result = asyncio.run(full())
        self.assertEqual("degraded", result.status)
        self.assertNotIn("conversation_translate", result.timing_ms)
        self.backend.calls.clear()
        settings = replace(
            self.engine.settings, literal_search=True, rerank_enabled=False
        )
        self.engine = ConversationEngine(settings, self.backend)
        result = self.run_turn(query=request.query)
        self.assertIsNotNone(result.search)
        self.assertNotIn("conversation_translate", result.timing_ms)
        self.assertEqual(["retrieve"], [op for op, *_ in self.backend.calls])

    def test_count_waits_for_the_search_slot_before_translating(self):
        self.backend.plan = {"kind": "count", "topic": "air quality"}
        self.backend.translation = {"topic_zh": "空氣品質"}
        request = TurnRequest(query="How many air quality datasets?")

        async def queued():
            async with self.engine.slots.claim("search"):
                task = asyncio.create_task(
                    self.engine.turn(request, "test", "guest")
                )
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                self.assertEqual([], self.backend.calls)
            return await task

        result = asyncio.run(queued())
        self.assertIn(
            "“air” and “quality” or, in Chinese, “空氣品質”", answer(result)
        )
        self.assertEqual(0, self.engine.slots.used)

    def test_busy_translation_is_not_a_missing_translation(self):
        call = self.backend.call

        async def busy(operation, payload, timeout):
            if operation == "conversation_translate":
                raise Busy()
            return await call(operation, payload, timeout)

        self.backend.plan = {"kind": "count", "topic": "air quality"}
        with patch.object(self.backend, "call", busy):
            reply = self.run_turn(query="How many air quality datasets?")
        self.assertEqual("unavailable", reply.status)
