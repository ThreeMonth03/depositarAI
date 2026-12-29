"""Exercise catalog questions through the same planner and turn as search."""

import asyncio
import json
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from depositarai.api.conversation import translation
from depositarai.api.conversation.agents.load import DEFAULT
from depositarai.api.conversation.context import TURN_DEADLINE_S, TurnContext
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.execute.search import TRANSLATION_DEADLINE_S
from depositarai.api.conversation.flow import MessagePiece, prepare
from depositarai.api.conversation.message import Judged, MessageReading
from depositarai.api.conversation.planning import (
    CountCatalog,
    PlannerDecision,
    count_scope,
)
from depositarai.api.conversation.turn.ask import Reply
from depositarai.api.conversation.turn.mention_parts import (
    MAX_MENTIONS,
    Mention,
)
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval.index import code_area_members
from depositarai.api.shared.admission import (
    Busy,
    FairQueue,
    ScoreCacheSessionKey,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.stages import capture_stages
from depositarai.catalog.query import normalize_query
from tests.support.answer_model import answering
from tests.support.dataset_fixtures import (
    ConversationFixture,
    browse_bundle,
    in_memory,
)

BROWSE = "depositarai.api.conversation.execute.periods"


def count_once(topic=None, **fields):
    """Count, and fail in the second try, which offers no count."""
    first = {"kind": "count", "topic": topic, **fields}
    failed = {"error": "planner_incomplete"}
    return lambda payload: failed if payload["second_try"] else first


def answer(reply: TurnResponse):
    return reply.followup_notice or reply.message


class CatalogQuestions(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        self.backend = ConversationFixture()
        settings = Settings(
            "a" * 40, "b" * 64, Path("catalog"), Path("key"), True, 20
        )
        self.engine = ConversationEngine(settings, self.backend)
        self.bundle = browse_bundle()
        self.rows = list(self.bundle.condition_metadata.values())
        self.engine.search.facets.bundle = self.bundle

        def members(settings, place):
            return code_area_members(self.bundle.condition_metadata, place)

        self.enterContext(patch(f"{BROWSE}.area_members", members))
        self.enterContext(
            patch(f"{BROWSE}.sealed_bundle", return_value=self.bundle)
        )

    def run_turn(self, session=None, **fields):
        return asyncio.run(
            self.engine.turn(TurnRequest(**fields), "test", session=session)
        )

    def ask(
        self,
        query,
        kind="count",
        topic=None,
        roles=None,
        back_to=None,
        **fields,
    ):
        self.backend.plan = {
            "kind": kind,
            "topic": topic,
            "roles": roles or {},
            **({"back_to": back_to} if back_to else {}),
        }
        self.backend.calls.clear()
        reply = self.run_turn(query=query, top_k=1, **fields)
        self.assertEqual(reply.reason, "catalog_count")
        previous = fields.get("state", SearchState())
        if reply.count_selection:
            self.assertEqual(reply.state, reply.count_selection.scope)
            self.assertEqual(reply.state, reply.plan.apply(previous))
            self.assertEqual("catalog-selection", reply.search.ranking)
            self.assertTrue(reply.followup_notice)
        else:
            self.assertIsNone(reply.plan)
            self.assertIsNone(reply.search)
            self.assertEqual(previous, reply.state)
        operations = ["scope", "conversation_plan"]
        if (
            (topic or getattr(fields.get("state"), "topic", ""))
            and topic != "發布者"
            and reply.status == "ok"
        ):
            operations.append("conversation_translate")
        self.assertEqual(operations, [op for op, *_ in self.backend.calls])
        return reply

    def test_count_reply_is_the_current_list_in_one_turn(self):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _project_result, _settle

        self._titles(["water quality"] * 5)
        self.backend.plan = {"kind": "count", "topic": "water quality"}
        question = TurnRequest(
            query="How many datasets are about water quality?", top_k=2
        )
        reply = asyncio.run(self.engine.turn(question, "test"))
        self.assertEqual("catalog_count", reply.reason)
        self.assertIsNotNone(reply.search)
        self.assertEqual(2, len(reply.search.cards))
        self.assertTrue(reply.search.more_relevant)
        self.assertIn("5 datasets match", reply.followup_notice)
        self.assertEqual(reply.state, reply.count_selection.scope)
        self.assertEqual(reply.state, reply.plan.apply(question.state))
        session = Session(expires=1)
        _settle(
            session,
            type(reply).model_validate_json(reply.model_dump_json()),
            question,
        )
        self.assertEqual(1, session.version)
        self.assertEqual(reply.state, session.state)
        self.assertEqual(reply.count_selection, session.current_count)
        self.assertEqual(
            reply.count_selection, session.saved_search(1).count_selection
        )
        result = _project_result(session, reply)
        self.assertNotIn("count_selection", result)
        self.assertNotIn("count_version", result)
        self.assertEqual(reply.followup_notice, result["followup_notice"])

    def test_contract_controls_count_before_the_index_is_read_again(self):
        from depositarai.api.conversation.app import Turn, _respond
        from depositarai.api.conversation.execute import periods
        from depositarai.api.conversation.wire.turn_replies import (
            TURN_CONTRACT_HEADER,
        )
        from depositarai.transport.version import SUPPORTED_CONTRACTS
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _project_result, _settle

        self.backend.plan = {"kind": "count"}
        question = TurnRequest(query="How many datasets?")
        for version in SUPPORTED_CONTRACTS:
            with self.subTest(version=version):
                view = Turn()
                view.engine = self.engine
                headers = {TURN_CONTRACT_HEADER: str(version)}
                view.request = SimpleNamespace(headers=headers)
                with patch(
                    f"{BROWSE}._selected_search",
                    wraps=periods._selected_search,
                ) as listing:
                    reply = asyncio.run(
                        view.run_turn(question, "test", (None, None, None))
                    )
                self.assertEqual(version == 40, listing.called)
                data = _respond(reply, headers).data
                received = TurnResponse.model_validate(data)
                session = Session(expires=1)
                _settle(session, received, question)
                page = _project_result(session, received)
                self.assertEqual(1, session.version)
                if version == 40:
                    self.assertTrue(page["search"]["cards"])
                    self.assertEqual(
                        received.count_selection, session.current_count
                    )
                    continue
                self.assertIsNone(data["search"])
                self.assertIsNone(data["plan"])
                self.assertEqual(
                    "The catalog has 5 datasets.", data["message"]
                )
                self.assertEqual(SearchState(), session.state)
                self.assertEqual(version == 39, "count_selection" in data)
                self.assertNotIn("count_selection", page)
                if version == 39:
                    self.assertTrue(page["catalog_count"])

    def test_final_eligibility_failure_keeps_only_the_answer(self):
        self.backend.plan = {"kind": "count"}
        with (
            patch(
                "depositarai.api.conversation.execute.answer.withdrawn_page"
            ) as check,
            capture_stages(True) as trace,
        ):
            check.side_effect = lambda turn, _: turn.response(
                "unavailable", "Unavailable"
            )
            reply = self.run_turn(query="How many datasets?")
        check.assert_called_once()
        self.assertIsNone(reply.search)
        self.assertIsNone(reply.plan)
        self.assertEqual("The catalog has 5 datasets.", reply.message)
        self.assertNotIn("Commit", trace.turn_data()["planning"])

    def test_listing_error_keeps_the_answer_without_a_commit(self):
        self.backend.plan = {"kind": "count"}
        with patch(f"{BROWSE}._selected_search", side_effect=OSError):
            reply = self.run_turn(query="How many datasets?")
        self.assertEqual("The catalog has 5 datasets.", reply.message)
        self.assertIsNone(reply.search)
        self.assertIsNone(reply.plan)

    def test_failed_listing_keeps_the_count_and_previous_state(self):
        self.backend.plan = {"kind": "count"}
        state = SearchState(topic="water")
        with patch(f"{BROWSE}._selected_search", return_value=None) as listing:
            reply = self.run_turn(
                query="How many datasets in the whole catalog?", state=state
            )
        listing.assert_called_once()
        self.assertEqual("catalog_count", reply.reason)
        self.assertEqual("The catalog has 5 datasets.", reply.message)
        self.assertEqual(state, reply.state)
        self.assertIsNone(reply.plan)
        self.assertIsNone(reply.search)

    def test_another_spelling_of_the_same_subject_is_still_counted(self):
        for saved, query, topic in (
            ("臺灣", "台灣有幾筆資料集？", "台灣"),
            ("“air quality”", "How many about air quality?", "air quality"),
            ("Air Quality", "How many about “air quality”?", "air quality"),
        ):
            with self.subTest(saved=saved):
                state = SearchState(topic=saved)
                self.assertEqual(
                    "ok", self.ask(query, topic=topic, state=state).status
                )

    def _titles(self, titles):
        for index, doc in enumerate(self.bundle.documents):
            title = titles[index] if index < len(titles) else ""
            doc.update(title=title, notes="")

    def test_words_can_cross_fields_but_a_quoted_phrase_cannot(self):
        for doc, (title, notes) in zip(
            self.bundle.documents,
            (
                ("Air", "Quality"),
                ("Report", "AIR   QUALITY"),
                ("Quality of air", ""),
                ("空氣品質監測", ""),
                ("Air", ""),
            ),
            strict=True,
        ):
            doc.update(title=title, notes=notes)
        self.backend.translation = {"topic_zh": "空氣品質"}
        words = self.ask(
            "How many datasets are about air quality?", topic="air quality"
        )
        self.assertEqual(
            "4 datasets match: title and description together contain both "
            "“air” and “quality” or, in Chinese, “空氣品質”.",
            answer(words),
        )
        for topic in ("air quality", '"air quality"', "Air Quality"):
            with self.subTest(topic=topic):
                title = topic.strip('"')
                phrase = self.ask(
                    f'How many datasets mention "{title}"?',
                    topic=topic,
                )
                self.assertEqual(
                    "2 datasets match: title or description contains the "
                    f"exact phrase “{title}” or, in Chinese, “空氣品質”.",
                    answer(phrase),
                )
                self.assertEqual(self.backend.calls[-1][1], {"topic": title})
        self.backend.translation = {"topic_zh": None}
        single = self.ask("How many air datasets?", topic="air")
        self.assertEqual(
            "4 datasets match: title or description contains “air”.",
            answer(single),
        )

    def test_quoted_words_keep_their_endings_and_dataset_nouns(self):
        for doc, title in zip(
            self.bundle.documents,
            ("Earthquake data", "Earthquakes", "Earthquake", "data", ""),
            strict=True,
        ):
            doc.update(title=title, notes="")
        for text in ("Earthquake data", "Earthquakes"):
            with self.subTest(text=text):
                reply = self.ask(
                    f'How many datasets contain "{text}"?', topic=text
                )
                self.assertIn("1 dataset matches:", answer(reply))
                self.assertIn(f"“{text}”", answer(reply))

    def test_a_quotation_keeps_its_words_inside_a_longer_subject(self):
        for query, topic, titles, basis in (
            (
                'How many datasets about rivers "open data"?',
                "rivers open data",
                ("Open data on rivers", "Open the rivers", "Rivers"),
                "both “rivers” and the exact phrase “open data”",
            ),
            (
                'How many "about time" surveys?',
                "about time surveys",
                ("Surveys: about time", "Time surveys", "About surveys"),
                "both the exact phrase “about time” and “surveys”",
            ),
            (
                'How many "people\'s park" trails?',
                "people's park trails",
                ("People’s park trail", "Park trail of the people", "Trail"),
                "both the exact phrase “people's park” and “trails”",
            ),
            (
                'How many datasets on "air" and "quality"?',
                "air and quality",
                ("Air quality", "Air", "Quality and more"),
                "both “air” and “quality”",
            ),
        ):
            with self.subTest(query=query):
                self._titles(titles)
                self.assertEqual(
                    "1 dataset matches: title and description together "
                    f"contain {basis}.",
                    answer(self.ask(query, topic=topic)),
                )

    def test_a_han_quotation_keeps_its_words_and_drops_the_joining_one(self):
        for query, topic, titles, words in (
            (
                "交通「開放資料」有幾筆？",
                "交通開放資料",
                ("交通的開放資料", "交通開放空間", "開放資料"),
                "「交通」和「開放資料」",
            ),
            (
                "河川「監測資料」有幾筆？",
                "河川「監測資料」",
                ("河川的監測資料", "河川監測站", "資料"),
                "「河川」和「監測資料」",
            ),
            (
                "「空氣」和「品質」有幾筆資料集？",
                "空氣和品質",
                ("空氣品質", "空氣", "品質和其他"),
                "「空氣」和「品質」",
            ),
        ):
            with self.subTest(query=query):
                self._titles(titles)
                self.assertEqual(
                    f"有 1 筆資料集符合：標題和描述合起來包含{words}。",
                    answer(self.ask(query, topic=topic)),
                )

    def test_han_is_one_part_and_quoted_translation_is_a_phrase(self):
        for doc, (title, notes) in zip(
            self.bundle.documents,
            (
                ("空氣", "品質"),
                ("空氣的品質", ""),
                ("每日空氣品質監測", ""),
                ("Air", "quality"),
                ("Air quality", "空氣品質"),
            ),
            strict=True,
        ):
            doc.update(title=title, notes=notes)
        plain = self.ask("空氣品質有幾筆資料集？", topic="空氣品質")
        self.assertEqual(
            "有 2 筆資料集符合：標題或描述包含「空氣品質」。", answer(plain)
        )
        self.backend.english = {"topic_en": ["air quality"]}
        translated = self.ask("空氣品質有幾筆資料集？", topic="空氣品質")
        self.assertEqual(
            "有 3 筆資料集符合：標題和描述合起來包含「空氣品質」，"
            "或英文「air」和「quality」。",
            answer(translated),
        )
        quoted = self.ask("「空氣品質」有幾筆資料集？", topic="空氣品質")
        self.assertEqual(
            "有 2 筆資料集符合：標題或描述包含「空氣品質」，"
            "或英文完整詞組「air quality」。",
            answer(quoted),
        )

    def test_count_in_force_uses_the_saved_subject_and_names_the_parts(self):
        for doc in self.bundle.documents:
            doc.update(title="air", notes="quality")
        for topic, expected in (
            (
                "air quality",
                "5 datasets match: title and description together contain "
                "both “air” and “quality”.",
            ),
            (
                "“air quality”",
                "No dataset matches: title or description contains the "
                "exact phrase “air quality”.",
            ),
        ):
            state = SearchState(topic=topic)
            reply = self.ask("How many of these?", state=state)
            self.assertEqual(expected, answer(reply))
            self.assertEqual(state, reply.state)

    def test_only_the_quoted_part_requires_adjacency(self):
        for doc, title in zip(
            self.bundle.documents,
            ("water quality", "water", "quality water", "water", "water"),
            strict=True,
        ):
            doc.update(title=title, notes="rivers quality")
        reply = self.ask(
            'How many "water quality" rivers datasets?',
            topic="water quality rivers",
        )
        self.assertEqual(
            "1 dataset matches: title and description together contain "
            "both the exact phrase “water quality” and “rivers”.",
            answer(reply),
        )

    def test_count_keeps_the_visitors_spelling(self):
        self.bundle.documents[0].update(title="臺灣", notes="")
        reply = self.ask("台灣有幾筆資料集？", topic="台灣")
        self.assertIn("有 1 筆資料集符合", answer(reply))
        self.assertIn("「台灣」", answer(reply))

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

    def test_a_site_step_can_supply_a_count_without_an_answer_model(self):
        request = TurnRequest(query="How many air quality datasets?")
        turn = TurnContext(
            replace(
                self.engine.settings, literal_search=True, rerank_enabled=False
            ),
            self.backend,
            self.engine.search,
            request,
            "test",
            arrived=0,
            started=0,
        )
        read = MessageReading(request.state, (), False)
        decision = PlannerDecision(
            Judged(read, ("count",)), Reply(kind="count", topic="air quality")
        )
        _, reply = asyncio.run(CountCatalog().run(turn, decision))
        self.assertEqual(reply.reason, "catalog_count")
        self.assertIn("“air” and “quality”", answer(reply))
        self.assertEqual(self.backend.calls, [])

    def test_a_site_step_can_pass_ordinary_plans_through_count(self):
        counter = CountCatalog()
        counter.connected = frozenset({"search", "answered"})
        for query in ("river water quality", "氣候"):
            request = TurnRequest(query=query)
            turn = TurnContext(
                self.engine.settings,
                self.backend,
                self.engine.search,
                request,
                "test",
                arrived=0,
                started=0,
            )
            read = MessageReading(request.state, (), False)
            decision = PlannerDecision(
                Judged(read, ("new_search",)),
                Reply(kind="new_search", topic=query),
            )
            self.assertEqual(
                ("search", decision), asyncio.run(counter.run(turn, decision))
            )
        self.assertEqual(self.backend.calls, [])

    def test_turn_deadline_counts_from_arrival_including_its_wait(self):
        async def queued():
            loop = asyncio.get_running_loop()
            arrived = now = int(loop.time())
            request = TurnRequest(query="氣候")
            with (
                patch.object(loop, "time", lambda: now),
                patch(
                    "depositarai.api.conversation.engine.time",
                    SimpleNamespace(monotonic=loop.time),
                ),
                patch.object(
                    asyncio, "timeout_at", wraps=asyncio.timeout_at
                ) as timeout,
            ):
                async with self.engine.slots.claim("first"):
                    task = asyncio.create_task(
                        self.engine.turn(request, "wait", "b")
                    )
                    await asyncio.sleep(0)
                    self.assertFalse(task.done())
                    now += 2
                result = await task
            self.assertEqual("ok", result.status)
            self.assertEqual(2000, result.timing_ms["queue"])
            timeout.assert_called_with(arrived + TURN_DEADLINE_S)

        asyncio.run(queued())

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

    def test_a_count_names_the_unapplied_exclusion(self):
        for query, topic, value in (
            ("How many bird datasets except gulls?", "bird", "gulls"),
            ("鳥類資料集有幾筆，不要海鷗？", "鳥類", "海鷗"),
        ):
            with self.subTest(query=query):
                result = self.ask(query, topic=topic)
                self.assertEqual("ok", result.status)
                (notice,) = result.notices
                self.assertEqual("conditions_omitted", notice.items[0]["code"])
                self.assertIn(value, notice)

    def test_a_later_question_keeps_the_count_in_history(self):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _settle

        session = Session(expires=1)
        question = TurnRequest(query="How many datasets?")
        _settle(session, self.ask(question.query), question)
        self.assertIsNotNone(session.saved_search(1).count_selection)
        self.backend.plan = {"kind": "new_search", "topic": "water"}
        later = TurnRequest(query="water")
        _settle(session, self.run_turn(query=later.query), later)
        self.assertIsNone(session.saved_search(2).count_selection)
        self.assertIsNone(session.pending_count)
        self.assertIsNotNone(session.saved_search(1).count_selection)

    def test_count_page_has_no_summary_offer(self):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _project_result, _settle

        query = "How many datasets are there?"
        result = self.ask(query)
        session = Session(expires=1)
        _settle(session, result, TurnRequest(query=query))
        self.assertTrue(session.state.browse)
        self.assertIsNone(session.overview)
        self.assertNotIn("catalog_count", _project_result(session, result))
        self.assertFalse(session.can_overview(session.version))

    def test_page_language_wins_over_the_question(self):
        self.assertIn(
            "The catalog has 5 datasets.",
            answer(self.ask("有幾筆資料集？", locale="en")),
        )
        self.assertIn(
            "目錄共有 5 筆資料集。",
            answer(self.ask("How many datasets?", locale="zh-TW")),
        )

    def test_failed_area_lookup_never_counts_the_whole_catalog(self):
        with patch(f"{BROWSE}.area_members", side_effect=ValueError):
            self.backend.plan = {"kind": "count", "roles": {"台南": "include"}}
            with self.assertLogs("depositarai.api.conversation") as logs:
                reply = self.run_turn(query="台南有幾筆資料集？")
        self.assertEqual("unavailable", reply.status)
        (failure,) = (json.loads(row.getMessage()) for row in logs.records)
        self.assertEqual("conversation_failed", failure["event"])
        self.assertEqual("eligibility_unavailable", failure["stage"])
        self.assertIsNone(reply.search)
        self.assertIn("統計", answer(reply))
        self.assertIn("稍後再試", answer(reply))

    def test_count_and_restore_keep_the_place_and_subject(self):
        for query, topic, subject, area, code, label in (
            (
                "How many water quality datasets near Sun Moon Lake?",
                "water quality",
                "Sun Moon Lake water quality",
                "near:10008090",
                "10008090",
                "魚池鄉",
            ),
            (
                "日月潭附近的水質有幾筆資料集？",
                "水質",
                "日月潭 水質",
                "near:10008090",
                "10008090",
                "魚池鄉",
            ),
            (
                "How many water quality datasets near Nantou County?",
                "water quality",
                "water quality",
                "near:10008",
                "10008090",
                "南投縣",
            ),
            (
                "How many noise datasets near Kaohsiung Station in 2020, CSV?",
                "noise",
                "Kaohsiung Station noise",
                "county:64000",
                "64000010",
                "Kaohsiung",
            ),
            (
                "基隆市中正公園的步道有幾筆資料集？",
                "步道",
                "中正公園 步道",
                "county:10017",
                "10017010",
                "基隆市",
            ),
        ):
            with self.subTest(query=query):
                for doc in self.bundle.documents:
                    doc["title"] = subject
                self.rows[2]["extent"]["codes"] = [code]
                roles = {"1": "include"}
                if "CSV" in query:
                    roles.update({"2": "include", "3": "include"})
                reply = self.ask(query, topic=topic, roles=roles)
                self.assertEqual("ok", reply.status, answer(reply))
                self.assertIn(label, answer(reply))
                for word in subject.split():
                    self.assertIn(word, answer(reply))
                if "CSV" in query:
                    self.assertIn("2020", answer(reply))
                    self.assertIn("CSV", answer(reply))
                page = reply
                self.assertEqual(subject, page.state.topic)
                self.assertEqual(area, page.state.place)
                self.assertEqual(answer(reply), page.followup_notice)
                self.assertEqual(1, len(page.search.cards))
                self.assertEqual(
                    self.bundle.documents[2]["dataset_id"],
                    page.search.cards[0].dataset_id,
                )

    def test_a_nearby_count_adds_the_place_to_the_saved_subject(self):
        state = SearchState(topic="water quality")
        self.bundle.documents[0]["title"] = "Sun Moon Lake water quality"
        self.rows[0]["extent"]["codes"] = ["10008090"]
        reply = self.ask(
            "How many of them are near Sun Moon Lake?",
            state=state,
            roles={"1": "include"},
        )
        self.assertEqual(reply.state, reply.count_selection.scope)
        self.assertIn("魚池鄉", answer(reply))
        self.assertIn("Lake", answer(reply))
        page = reply
        self.assertEqual("Sun Moon Lake water quality", page.state.topic)
        self.assertEqual("near:10008090", page.state.place)

    def test_a_named_place_counts_the_same_after_a_count_and_a_list(self):
        for subject, place, query in (
            ("water", "Sun Moon Lake", "How many of them are near {}?"),
            ("水質", "日月潭", "這些有幾筆在{}附近？"),
        ):
            self._titles([f"{place} {subject}", subject, subject])
            for row in self.rows[:3]:
                row["extent"]["codes"] = ["10008090"]
            first = self.ask(f"How many {subject} datasets?", topic=subject)
            self.assertIn("3", answer(first))
            for saved in None, first.count_selection:
                with self.subTest(subject=subject, after_a_count=bool(saved)):
                    reply = self.ask(
                        query.format(place),
                        state=SearchState(topic=subject),
                        roles={"1": "include"},
                        previous_count=saved,
                    )
                    self.assertEqual(f"{place} {subject}", reply.state.topic)
                    self.assertEqual(1, len(reply.search.cards))
                    self.assertFalse(reply.search.more_relevant)
                    self.assertIn("1", answer(reply))

    def test_a_place_does_not_license_an_invented_subject(self):
        self.backend.plan = count_once("invented", roles={"1": "include"})
        reply = self.run_turn(
            query="How many water quality datasets near Sun Moon Lake?"
        )
        self.assertNotEqual("catalog_count", reply.reason)
        self.assertIsNone(reply.count_selection)
        self.assertNotIn("invented", reply.state.topic)

    def test_topic_does_not_drop_the_county_filter(self):
        for doc in self.bundle.documents:
            doc["title"] = "水質"
        reply = self.ask(
            "台南有幾筆水質資料集？", topic="水質", roles={"台南": "include"}
        )
        self.assertIn("有 4 筆資料集符合：標題或描述", answer(reply))
        self.backend.plan = {
            "kind": "new_search",
            "roles": {"台南": "include"},
        }
        browse = self.run_turn(query="找台南的資料")
        self.assertEqual(4, browse.search.condition_counts.match)

    def test_dataset_classifiers_do_not_become_a_subject(self):
        for query in (
            "有幾個資料集是CSV？",
            "有多少個CSV資料集？",
            "請問有多少個CSV資料集？",
        ):
            with self.subTest(query=query):
                reply = self.ask(query, roles={"CSV": "include"})
                self.assertIn("有 1 筆資料集符合：格式 CSV。", answer(reply))

    def test_only_the_count_without_a_topic_includes_the_csv(self):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _project_result, _settle

        for doc in self.bundle.documents:
            doc.update(title="rainfall", notes="")
        self.backend.translation = {"topic_zh": "火山"}
        with_topic = self.ask(
            "How many volcano datasets have a CSV file?",
            topic="volcano",
            roles={"CSV": "include"},
        )
        self.assertIn("No dataset matches:", answer(with_topic))
        session = Session(expires=1)
        request = TurnRequest(
            query="How many volcano datasets have a CSV file?"
        )
        _settle(session, with_topic, request)
        self.assertNotIn("count_version", _project_result(session, with_topic))
        without_topic = self.ask(
            "How many datasets have a CSV file?", roles={"CSV": "include"}
        )
        self.assertIn("1 dataset matches: format CSV.", answer(without_topic))

    def test_only_unknowns_keep_the_basis_and_doubt_in_one_sentence(self):
        self._titles(["groundwater", "groundwater", "rainfall"])
        self.rows[0]["resource_declared_formats"] = [""]
        self.backend.translation = {"topic_zh": "地下水"}
        for kind in ("count", "top_publisher", "years"):
            with self.subTest(kind=kind):
                reply = self.ask(
                    "How many CSV datasets about groundwater are there?",
                    kind,
                    "groundwater",
                    roles={"CSV": "include"},
                )
                self.assertEqual(
                    "No confirmed match: title or description contains "
                    "“groundwater” or, in Chinese, “地下水”, format CSV. "
                    "1 dataset can’t be checked, because the catalog "
                    "doesn’t say enough about it.",
                    answer(reply),
                )

    def test_only_unknowns_in_both_languages(self):
        for row in self.rows[:3]:
            row["resource_declared_formats"] = [""]
        for locale, expected in (
            (
                "en",
                "No confirmed match: format CSV. 3 datasets can’t be "
                "checked, because the catalog doesn’t say enough about "
                "them.",
            ),
            (
                "zh-TW",
                "沒有確認符合的資料集：格式 CSV。另有 3 筆的資訊不足，"
                "無法確認是否符合。",
            ),
        ):
            with self.subTest(locale=locale):
                reply = self.ask(
                    "How many datasets have a CSV file?",
                    roles={"CSV": "include"},
                    locale=locale,
                )
                self.assertEqual(expected, answer(reply))
                self.assertIsNone(reply.count_selection)

    def test_counts_before_page_limit_and_separates_unknowns(self):
        self.rows[1]["resource_declared_formats"] = [""]
        reply = self.ask(
            "How many datasets have a CSV file?", roles={"CSV": "include"}
        )
        self.assertIn("CSV", answer(reply))
        self.assertIn("1 dataset matches: format CSV.", answer(reply))
        self.assertIn("1 more can’t be checked", answer(reply))
        self.assertEqual(["CSV"], reply.state.formats.include)

    def expand_count(self, page, *, withdraw=False):
        from depositarai.website_backend.sessions import (
            SESSION_FIELDS,
            Session,
            SessionRecord,
            Sessions,
            encode_session,
        )
        from depositarai.website_backend.turn import _project_result, _settle
        from depositarai.website_backend.user_turn import (
            upstream_turn,
            user_turn,
        )

        page = TurnResponse.model_validate_json(page.model_dump_json())
        session = Session(expires=1)
        _settle(session, page, TurnRequest(query="How many datasets?"))
        result = _project_result(session, page)
        self.assertNotIn("count_selection", result)
        self.assertNotIn("count_version", result)
        self.assertEqual(session.version, 1)
        if withdraw:
            self.withdraw(session)
        self.assertTrue(page.search.more_relevant)
        record = SessionRecord.model_validate_json(encode_session(session))
        restored = Session(
            expires=1,
            **{name: getattr(record, name) for name in SESSION_FIELDS},
        )
        request = upstream_turn(
            user_turn({"version": 1, "edit": {"op": "repeat"}, "top_k": 20}),
            restored,
            Sessions(),
            {"reference_time": "2026-01-01T00:00:00Z", "timezone": "UTC"},
        )
        self.backend.calls.clear()
        other = asyncio.run(self.engine.turn(request, "expanded"))
        self.assertEqual([], self.backend.calls)
        self.assertEqual(page.followup_notice, other.followup_notice)
        self.assertEqual(
            page.search.cards, other.search.cards[: len(page.search.cards)]
        )
        self.assertFalse(other.search.more_relevant)
        return other

    def test_opening_a_count_keeps_the_ranked_search_of_the_same_topic(self):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _settle

        self._titles(["water"] * 5)
        session = Session(expires=1)
        self.backend.plan = {"kind": "new_search", "topic": "water"}
        search = TurnRequest(query="water")
        ranked = self.run_turn(**search.model_dump())
        _settle(session, ranked, search)
        self.assertEqual("water", session.state.topic)
        question = TurnRequest(
            query="How many of these are there?", state=session.state
        )
        count = self.ask(question.query, state=session.state)
        _settle(session, count, question)
        saved = session.saved_search(2)
        opening = ConditionEditRequest(
            state=session.state,
            edit={"op": "restore", "state": saved.state},
            count_selection=saved.count_selection,
        )
        page = asyncio.run(self.engine.turn(opening, "page"))
        _settle(session, page, opening)
        self.assertEqual(ranked.state, page.state)
        self.assertEqual(answer(count), page.followup_notice)
        first = session.saved_search(1)
        self.assertIsNone(first.count_selection)
        self.assertEqual(ranked.retrieval_text, first.retrieval_text)
        self.assertEqual(
            saved.count_selection, session.saved_search(3).count_selection
        )

    def withdraw(self, session):
        from depositarai.website_backend.trace import SearchTrace

        sink = SimpleNamespace(
            revoke=lambda *_: "complete",
            status=lambda _: {
                "capture_status": "revoked",
                "deletion_status": "complete",
            },
        )
        settings = SimpleNamespace(trace_limits=SimpleNamespace(ttl_seconds=1))
        trace = SearchTrace(settings, sink)

        session.shared_search_id = "shared"
        trace.withdraw(session)
        self.assertIsNone(session.pending_count)
        self.assertEqual("complete", session.deletion_status)

    def test_withdrawal_keeps_load_more_on_the_same_list(self):
        count = self.ask("How many datasets?")
        page = self.expand_count(count, withdraw=True)
        self.assertEqual(answer(count), page.followup_notice)
        self.assertEqual(5, len(page.search.cards))

    def test_count_opens_exact_records_in_both_languages(self):
        self.rows[1]["resource_declared_formats"] = [""]
        self.rows[2]["publisher"] = ["Bay Lab"]
        self.bundle.documents[2]["organization_id"] = "bay"
        self.engine.search.facets.bundle = replace(self.bundle)
        self.rows[0]["temporal"] = {"start": "2019", "end": "2019"}
        self.rows[1]["temporal"] = {"start": None, "end": None}
        self._titles(["air quality", "air", "空氣品質", "quality of air"])
        self.backend.translation = {"topic_zh": "空氣品質"}
        self.backend.english = {"topic_en": ["air quality"]}
        for en, zh, indices, topics in (
            ("How many datasets have CSV?", "有幾筆 CSV 資料集？", [2], None),
            (
                "How many datasets in 2020?",
                "2020 年有幾筆資料集？",
                [2, 3, 4],
                None,
            ),
            (
                "How many datasets in Tainan?",
                "台南有幾筆資料集？",
                [0, 2, 3, 4],
                None,
            ),
            (
                "How many datasets published by Bay Lab?",
                "Bay Lab 發布了幾筆資料集？",
                [2],
                None,
            ),
            (
                "How many “air quality” datasets?",
                "「空氣品質」有幾筆資料集？",
                [0, 2],
                ("air quality", "空氣品質"),
            ),
        ):
            for lang, query in enumerate((en, zh)):
                with self.subTest(query=query):
                    count = self.ask(
                        query,
                        topic=topics[lang] if topics else None,
                        roles={} if topics else {"1": "include"},
                    )
                    page = (
                        self.expand_count(count) if len(indices) > 1 else count
                    )
                    self.assertEqual(
                        count.followup_notice, page.followup_notice
                    )
                    self.assertCountEqual(
                        [
                            self.bundle.documents[i]["dataset_id"]
                            for i in indices
                        ],
                        [card.dataset_id for card in page.search.cards],
                    )

    def test_count_expansion_keeps_both_scopes_and_excludes_unknowns(self):
        self._titles(["water"] * 5)
        self.rows[0]["resource_declared_formats"] = [""]
        state = SearchState.model_validate(
            {"topic": "water", "formats": {"include": ["PDF"]}}
        )
        count = self.ask(
            "How many of these are in Tainan?",
            roles={"1": "include"},
            state=state,
        )
        self.assertIn("2 datasets match", answer(count))
        self.assertIn("1 more can’t be checked", answer(count))
        page = self.expand_count(count)
        self.assertEqual(state.formats, page.state.formats)
        self.assertEqual("county:67000", page.state.place)
        self.backend.plan = {"kind": "refine", "roles": {"1": "include"}}
        later = self.run_turn(query="only 2020", state=page.state)
        self.assertEqual(state.formats, later.state.formats)
        self.assertEqual(page.state.place, later.state.place)
        self.assertEqual("2020", later.state.time.start)
        self.assertCountEqual(
            [self.bundle.documents[i]["dataset_id"] for i in (3, 4)],
            [card.dataset_id for card in page.search.cards],
        )

    def test_open_refuses_an_unchecked_area(self):
        count = self.ask(
            "How many datasets in Tainan?", roles={"1": "include"}
        )
        selection = count.count_selection
        request = ConditionEditRequest(
            state=count.state,
            edit={"op": "restore", "state": selection.scope},
            count_selection=selection,
        )
        with patch(f"{BROWSE}.area_members", side_effect=ValueError):
            page = asyncio.run(self.engine.turn(request, "page"))
        self.assertEqual("unavailable", page.status)
        self.assertIsNone(page.search)

    def test_open_refuses_a_changed_withdrawal_set_beyond_the_page(self):
        count = self.ask("How many datasets?")
        selection = count.count_selection
        request = ConditionEditRequest(
            state=count.state,
            edit={"op": "restore", "state": selection.scope},
            count_selection=selection,
            top_k=1,
        )
        # The new withdrawal is outside the page, but changes its total.
        withdrawn = self.bundle.documents[0]["dataset_id"]
        with patch(
            f"{BROWSE}.withdrawals",
            side_effect=[
                SimpleNamespace(ids=set()),
                SimpleNamespace(ids={withdrawn}),
            ],
        ):
            page = asyncio.run(self.engine.turn(request, "page"))
        self.assertEqual("unavailable", page.status)
        self.assertIsNone(page.search)

    def test_a_text_count_does_not_replace_the_current_count_page(self):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _settle

        session = Session(expires=1)
        first = TurnRequest(query="How many datasets?")
        page = self.ask(first.query)
        _settle(session, page, first)
        self.assertTrue(session.previous_dataset_ids)
        question = TurnRequest(
            query="How many volcano datasets?", state=session.state
        )
        text = self.ask(question.query, state=session.state, topic="volcano")
        self.assertIsNone(text.count_selection)
        _settle(session, text, question)
        self.assertEqual(session.version, 2)
        self.assertEqual(session.state, page.state)
        self.assertEqual(session.current_count, page.count_selection)
        self.assertEqual(
            session.previous_dataset_ids,
            tuple(card.dataset_id for card in page.search.cards),
        )

    def test_group_and_page_share_the_later_catalog_read(self):
        self.backend.plan = {"kind": "top_publisher"}
        for row, name in zip(
            self.rows, ("East",) * 3 + ("West",) * 2, strict=True
        ):
            row["publisher"] = [name]
        removed = self.bundle.documents[0]["dataset_id"]
        with patch(
            f"{BROWSE}.withdrawals",
            side_effect=[SimpleNamespace(ids=set())] * 2
            + [SimpleNamespace(ids={removed})] * 6,
        ):
            page = self.run_turn(
                query="Which publisher has the most datasets?"
            )
        self.assertEqual(4, len(page.search.cards))
        self.assertFalse(page.search.more_relevant)
        self.assertIn("4 datasets", answer(page))
        self.assertIn("East, West (2 each)", answer(page))

    def test_last_match_withdrawn_before_listing(self):
        self._titles(["water"])
        self.backend.plan = {"kind": "count", "topic": "water"}
        removed = self.bundle.documents[0]["dataset_id"]
        with patch(
            f"{BROWSE}.withdrawals",
            side_effect=[SimpleNamespace(ids=set())] * 2
            + [SimpleNamespace(ids={removed})] * 6,
        ):
            page = self.run_turn(query="How many water datasets?")
        self.assertIsNone(page.search)
        self.assertIsNone(page.count_selection)
        self.assertIn("No dataset matches", answer(page))

    def test_one_scan_for_the_group_and_cards(self):
        from depositarai.api.conversation.execute import periods

        with patch.object(
            periods, "_candidates", wraps=periods._candidates
        ) as scan:
            page = self.ask("Which years are covered?", "years")
        self.assertIn("2020", answer(page))
        scan.assert_called_once()

    def test_group_and_failed_translation_survive_repeat_and_restore(self):
        self._titles(["water"] * 5)
        self.backend.fail = "conversation_translate"
        for row in self.rows:
            row["publisher"] = ["East"]
        for kind, query, locale in (
            (
                "top_publisher",
                "Which publisher has the most water data?",
                "en",
            ),
            ("years", "Which years cover water datasets?", "zh-TW"),
        ):
            with self.subTest(kind=kind):
                page = self.ask(query, kind, "water", locale=locale)
                self.expand_count(page)
                saved = TurnResponse.model_validate_json(
                    page.model_dump_json()
                )
                self.rows[0]["temporal"] = {"start": "2018", "end": "2018"}
                self.rows[0]["publisher"] = ["West"]
                restored = ConditionEditRequest(
                    state=SearchState(topic="rain"),
                    edit={"op": "restore", "state": saved.state},
                    count_selection=saved.count_selection,
                )
                reply = asyncio.run(self.engine.turn(restored, "restore"))
                self.assertIn(
                    "East (4)" if kind == "top_publisher" else "2018",
                    answer(reply),
                )
                self.assertIn(
                    "only they were counted" if locale == "en" else "無法翻譯",
                    answer(reply),
                )

    def test_filter_after_count_keeps_the_index_translation(self):
        from depositarai.website_backend.sessions import Session, Sessions
        from depositarai.website_backend.turn import _settle
        from depositarai.website_backend.user_turn import (
            upstream_turn,
            user_turn,
        )

        self._titles(["water quality", "水質"])
        self.backend.translation = {"topic_zh": "水質"}
        self.backend.plan = {"kind": "new_search", "topic": "water quality"}
        session = Session(expires=1)
        initial = TurnRequest(query="water quality")
        _settle(session, self.run_turn(query=initial.query), initial)
        question = TurnRequest(query="How many of these?", state=session.state)
        count = self.ask(question.query, state=session.state)
        _settle(session, count, question)
        edit = upstream_turn(
            user_turn(
                {
                    "version": 2,
                    "edit": {
                        "op": "add",
                        "value": {
                            "group": "formats_include",
                            "values": ["PDF"],
                            "mode": "any",
                        },
                    },
                }
            ),
            session,
            Sessions(),
            {"reference_time": "2026-01-01T00:00:00Z", "timezone": "UTC"},
        )
        self.backend.calls.clear()
        asyncio.run(self.engine.turn(edit, "filter"))
        retrieval = next(
            p for op, p, _ in self.backend.calls if op == "retrieve"
        )
        self.assertEqual("water quality", retrieval["query"])
        self.assertEqual(["水質"], retrieval["alternates"])

    def follow_count(self, page, query, role="include"):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _settle

        session = Session(expires=1)
        _settle(session, page, TurnRequest(query="How many datasets?"))
        self.backend.plan = {"kind": "count", "roles": {"1": role}}
        request = TurnRequest(
            query=query, state=session.state, **session.previous_turn()
        )
        return asyncio.run(self.engine.turn(request, "follow"))

    def test_second_count_replaces_only_the_counted_field(self):
        self._titles(["water"] * 5)
        self.rows[0]["temporal"] = {"start": "2021", "end": "2021"}
        self.rows[0]["licence"] = ["cc-by-sa"]
        for row in self.rows[1:]:
            row["licence"] = ["cc-by"]
        for doc, row, name in zip(
            self.bundle.documents,
            self.rows,
            ("East",) * 3 + ("West",) * 2,
            strict=True,
        ):
            row["publisher"] = [name]
            doc["organization_id"] = name.lower()
        self.engine.search.facets.bundle = replace(self.bundle)
        state = SearchState(topic="water", place="county:67000")
        for first, second, role, total in (
            ("have PDF", "have CSV", "only", 1),
            ("in 2020", "in 2021", "include", 1),
            ("published by East", "published by West", "only", 2),
            ("have CC BY", "have CC BY-SA", "only", 1),
            ("in Taipei", "in Tainan", "include", 4),
        ):
            with self.subTest(first=first):
                page = self.ask(
                    f"How many of these {first}?",
                    roles={"1": "include"},
                    state=SearchState(topic="water")
                    if first == "in Taipei"
                    else state,
                )
                reply = self.follow_count(
                    page, f"How many of these {second}?", role
                )
                self.assertIsNotNone(reply.search, answer(reply))
                self.assertEqual(total, len(reply.search.cards), answer(reply))
                self.assertEqual("county:67000", reply.state.place)
        both = self.follow_count(
            self.ask(
                "How many have PDF?", state=state, roles={"1": "include"}
            ),
            "How many also have CSV?",
            "also",
        )
        self.assertIn("No dataset matches", answer(both))

    def test_count_does_not_replace_a_filter_set_before_the_counts(self):
        self._titles(["water"] * 5)
        state = SearchState.model_validate(
            {"topic": "water", "formats": {"include": ["PDF"]}}
        )
        page = self.ask(
            "How many are in Tainan?", state=state, roles={"1": "include"}
        )
        reply = self.follow_count(page, "How many have CSV?", "only")
        self.assertIn("No dataset matches", answer(reply))
        self.assertIn("format PDF", answer(reply))
        self.assertIn("format CSV", answer(reply))

    def test_of_them_reuses_the_quoted_subject_and_its_forms(self):
        self._titles(["water quality", "water ... quality", "水質"])
        page = self.ask(
            'How many "water quality" datasets?', topic="water quality"
        )
        self.assertIn("1 dataset matches", answer(page))
        self.backend.translation = {"topic_zh": "水質"}
        reply = self.follow_count(page, "How many of them are from Taipei?")
        self.assertIn("No dataset matches", answer(reply))
        self.assertIn("exact phrase", answer(reply))
        other = self.follow_count(page, "How many of them are in Tainan?")
        self.assertIn("1 dataset matches", answer(other))
        self.assertNotIn("水質", answer(other))

    def test_page_and_total_share_the_later_catalog_read(self):
        self.backend.plan = {"kind": "count"}
        withdrawn = self.bundle.documents[0]["dataset_id"]
        later = replace(
            self.bundle,
            documents=self.bundle.documents[:-1],
            manifest_sha256="c" * 64,
        )
        with (
            patch(f"{BROWSE}.sealed_bundle", side_effect=[self.bundle, later]),
            patch(
                f"{BROWSE}.withdrawals",
                side_effect=[SimpleNamespace(ids=set())] * 2
                + [SimpleNamespace(ids={withdrawn})] * 3,
            ),
        ):
            page = self.run_turn(query="How many datasets?")
        self.assertEqual("The catalog has 3 datasets.", page.followup_notice)
        self.assertEqual("c" * 64, page.search.catalog_manifest_sha256)
        self.assertCountEqual(
            [row["dataset_id"] for row in later.documents[1:]],
            [card.dataset_id for card in page.search.cards],
        )

    def test_town_count_and_browse_use_the_same_extent(self):
        for row, code in zip(
            self.rows,
            (None, None, "65000230", "65000100", "64000010"),
            strict=True,
        ):
            row["extent"] = (
                {"provenance": "inferred_region", "codes": [code]}
                if code
                else {"provenance": "unknown"}
            )
        self.rows[0]["inferred_county"] = "65000"
        count = self.ask(
            "How many datasets are about 淡水區?", roles={"1": "include"}
        )
        self.assertIn("1 dataset matches: 新北市淡水區", answer(count))
        self.assertIn("2 more can’t be checked", answer(count))
        self.backend.plan = {
            "kind": "new_search",
            "roles": {"1": "near"},
        }
        browse = self.run_turn(query="淡水區附近的資料集")
        self.assertEqual("near:65000100", browse.state.place)
        cards = {card.dataset_id: card for card in browse.search.cards}
        for row, relation, status in zip(
            self.bundle.documents[:4],
            ("county_only", "unknown", "nearby", "town"),
            ("unknown", "unknown", "match", "match"),
            strict=True,
        ):
            card = cards[row["dataset_id"]]
            self.assertEqual(status, card.condition_parts["place"])
            self.assertEqual(relation, card.place_relation)
        self.assertEqual(4, len(cards))

    def test_a_town_and_its_county_replace_each_other_on_follow_up(self):
        self.backend.translation = {"topic_zh": "水質"}
        state = SearchState()
        for query, role, area, prefix in (
            ("water quality near 淡水區", "near", "near:65000100", None),
            ("改成新北市", "include", "prefer:65000", "New Taipei"),
            ("改成淡水區附近", "near", "near:65000100", None),
        ):
            self.backend.plan = {
                "kind": "refine" if state.topic else "new_search",
                "topic": None if state.topic else "water quality",
                "roles": {"1": role},
            }
            result = self.run_turn(query=query, state=state)
            state = result.state
            self.assertEqual("water quality", state.topic)
            self.assertEqual(area, state.place)
            self.assertEqual(area, result.search.applied_conditions.place)
            self.assertEqual(
                f"{prefix} water quality" if prefix else None,
                result.ranking_query,
            )
            self.assertEqual("水質", result.retrieval_text.query_zh)

    def test_place_uses_membership_and_skips_withdrawals(self):
        self.rows[-1].pop("extent")
        removed = self.bundle.documents[0]["dataset_id"]
        with patch(
            f"{BROWSE}.withdrawals",
            return_value=SimpleNamespace(ids={removed}),
        ):
            reply = self.ask("台南有幾筆資料集？", roles={"台南": "include"})
        self.assertIn("臺南市", answer(reply))
        self.assertIn("有 2 筆資料集符合", answer(reply))
        self.assertIn("另有 1 筆的資訊不足", answer(reply))

    def test_publisher_ties_use_only_literal_title_or_notes(self):
        for doc in self.bundle.documents:
            doc.update(title="river", notes="", content="water")
        self.bundle.documents[0]["title"] = "Water and soil"
        self.bundle.documents[1]["notes"] = "water"
        self.bundle.documents[2]["notes"] = "water"
        self.rows[0]["publisher"] = ["B", "B"]
        self.rows[1]["publisher"] = ["A"]
        self.rows[3]["publisher"] = ["C"]
        reply = self.ask(
            "Which publisher has the most datasets about water?",
            "top_publisher",
            "water",
        )
        self.assertIn("title or description contains “water”", answer(reply))
        self.assertTrue(reply.search.more_relevant)
        self.assertEqual(1, len(reply.search.cards))
        self.assertIn("3 datasets match", reply.followup_notice)
        self.assertIn("A, B (1 each)", reply.followup_notice)
        self.assertIn("1 names no publisher.", answer(reply))

    def test_coverage_intervals_keep_gaps_and_ignore_file_years(self):
        for doc in self.bundle.documents:
            doc["title"] = "空氣品質"
        self.rows[0]["temporal"] = {"start": "2016", "end": "2018"}
        self.rows[1]["temporal"] = {"start": "2017", "end": "2019"}
        self.rows[2]["temporal"] = {"start": None, "end": None}
        self.rows[2]["title_coverage"] = {"start": "2022", "end": "2022"}
        self.rows[3]["temporal"] = {"start": "2021", "end": None}
        self.rows[3]["file_years"] = [2023]
        reply = self.ask("哪些年份有空氣品質資料？", "years", "空氣品質")
        self.assertTrue(reply.search.more_relevant)
        self.assertIn("2016–2020、2022", reply.followup_notice)
        self.assertIn("有 1 筆沒有標示完整的期間", answer(reply))
        self.assertNotIn("2023", answer(reply))

    def test_publisher_is_the_group_not_the_subject(self):
        self.rows[0]["publisher"] = ["A"]
        reply = self.ask("哪個發布者的資料集最多？", "top_publisher", "發布者")
        self.assertIn("目錄共有 5 筆資料集。", answer(reply))
        self.assertIn("發布最多的是 A（1 筆）。", answer(reply))
        english = self.ask(
            "Which publisher has the most datasets?", "top_publisher"
        )
        self.assertIn("A (1).", answer(english))

    def test_count_matches_whole_latin_words_and_both_scripts(self):
        for doc in self.bundle.documents:
            doc.update(
                title="Housing prices", notes="Business register, cafés"
            )
        self.bundle.documents[0]["title"] = "Rice, bus, café, 臺灣鐵路、水質"
        for topic in (
            "rice",
            "bus",
            "café",
            "台灣鐵路",
            "水質資料集",
            "rice data",
            "bus dataset",
            "rice datasets",
        ):
            with self.subTest(topic=topic):
                reply = self.ask(
                    f"How many {topic}?", topic=topic, locale="en"
                )
                self.assertIn("1 dataset matches: ", answer(reply))

    def test_count_uses_the_subject_without_the_dataset_noun(self):
        for doc in self.bundle.documents:
            doc.update(title="河川水質", notes="")
        reply = self.ask("有幾筆河川水質資料？", "count", "河川水質資料")
        self.assertIn("包含「河川水質」", answer(reply))
        self.assertIn("有 5 筆資料集符合", answer(reply))

    def test_more_than_ten_leaders_are_explicitly_truncated(self):
        for index, row in enumerate(self.rows):
            row["publisher"] = [f"P{index}{n}" for n in range(3)]
        reply = self.ask("哪個發布者的資料集最多？", "top_publisher")
        self.assertIn("僅列前 10 個", answer(reply))
        self.assertEqual(10, answer(reply).count("P"))
        self.assertNotIn("P40", answer(reply))

    def test_no_topic_or_filter_counts_the_whole_catalog(self):
        reply = self.ask("How many datasets are there?")
        self.assertIn("The catalog has 5 datasets.", answer(reply))
        reply = self.ask(
            "Which publisher has the most datasets?", "top_publisher"
        )
        self.assertIn("None of them names a publisher.", answer(reply))

    def test_total_of_catalog(self):
        for query in (
            "目錄裡總共有幾筆資料集？",
            "整個資料集目錄有幾筆資料集？",
            "資料庫裡有多少資料集？",
            "你們有幾筆資料集？",
            "這個網站有多少資料集？",
            "這裡一共有多少個資料集？",
            "目前有幾筆資料集？",
            "How many datasets are in the catalog?",
            "How many datasets are in the whole catalog?",
            "How many datasets does this site have in total?",
            "What is the total number of datasets?",
            "How many datasets can I search here?",
            "How many datasets are there?",
        ):
            for topic in (None, "目錄", "資料集", "datasets", "catalog"):
                with self.subTest(query=query, topic=topic):
                    self.backend.plan = {"kind": "count", "topic": topic}
                    self.backend.calls.clear()
                    reply = self.run_turn(query=query)
                    self.assertEqual("catalog_count", reply.reason)
                    self.assertEqual("ok", reply.status)
                    self.assertIsNotNone(reply.count_selection)
                    self.assertEqual("", reply.count_selection.scope.topic)
                    self.assertIn("5", answer(reply))
                    self.assertEqual(
                        ["scope", "conversation_plan"],
                        [op for op, *_ in self.backend.calls],
                    )

    def test_total_of_catalog_needs_no_other_subject(self):
        for query in (
            "目錄裡有幾筆水質資料集？",
            "How many datasets about the city hall's catalog?",
            "How many datasets about total nitrogen?",
            "How many datasets have total nitrogen in the catalog?",
            "How many datasets in the city catalog?",
            'How many datasets in the catalog about "catalog"?',
            'How many datasets about "total"?',
            "How many people live here?",
        ):
            for topic in (None, "catalog"):
                with self.subTest(query=query, topic=topic):
                    self.backend.plan = count_once(topic)
                    reply = self.run_turn(query=query)
                    self.assertIsNotNone(reply.search)
                    self.assertTrue(reply.search.cards)
                    self.assertEqual(SearchState(topic=query), reply.state)
        self.backend.plan = count_once()
        reply = self.run_turn(query="How many in the catalog?")
        self.assertIsNotNone(reply.search)
        reply = self.ask(
            "How many datasets about total nitrogen?", topic="total nitrogen"
        )
        self.assertIn("nitrogen", answer(reply))

    def test_total_of_catalog_respects_the_requested_scope(self):
        state = SearchState(topic="water")
        reply = self.ask(
            "How many here are CSV?", state=state, roles={"CSV": "include"}
        )
        self.assertEqual(state, reply.state.updated({"formats": None}))
        self.assertIn("water", answer(reply))
        self.assertIn("CSV", answer(reply))
        reply = self.ask(
            "How many datasets in the catalog are CSV?",
            roles={"CSV": "include"},
        )
        self.assertIn("CSV", answer(reply))
        reply = self.ask("How many datasets are there?", state=state)
        self.assertEqual(state, reply.state)
        self.assertIn("water", answer(reply))
        self.backend.plan = {"kind": "count", "topic": "catalog"}
        reply = self.run_turn(
            query="How many datasets in the catalog?", state=state
        )
        self.assertIsNotNone(reply.search)
        self.assertEqual(
            "How many datasets in the catalog?", reply.state.topic
        )
        self.backend.plan = {"kind": "count"}
        browse = SearchState(browse=True, place="county:67000")
        reply = self.run_turn(
            query="How many datasets in the catalog?", state=browse
        )
        self.assertIsNotNone(reply.search)

    def test_count_menu_includes_searches_in_force(self):
        key = self.bundle.documents[0]["dataset_id"]
        self.backend.plan = {"kind": "new_search", "topic": "water"}
        for fields in (
            {},
            {"state": SearchState(topic="water")},
            {"state": SearchState(browse=True)},
            {"state": SearchState(formats={"include": ["CSV"]})},
            {"previous_dataset_ids": [key]},
            {"map_area": "county:67000"},
        ):
            with self.subTest(fields=fields):
                self.backend.calls.clear()
                self.run_turn(query="Find water", **fields)
                payload = self.backend.calls[1][1]
                offered = not fields or (
                    "state" in fields and fields["state"].has_search
                )
                self.assertEqual(payload["counts"], offered)
                schema = payload["reply_schema"]
                first = schema.get("anyOf", [schema])[0]
                kinds = first["properties"]["kind"]["enum"]
                self.assertEqual("count" in kinds, offered)
                self.assertEqual("years" in kinds, not fields)

    def test_water_quality_with_format_and_open_period(self):
        for doc in self.bundle.documents:
            doc.update(title="water quality 水質", notes="")
        self.rows[2]["temporal"] = {"start": "2018", "end": "2019"}
        for query, topic in (
            (
                "How many CSV datasets about water quality since 2020?",
                "water quality",
            ),
            ("2020 年以後有幾筆水質的資料集提供 CSV？", "水質的"),
        ):
            with self.subTest(query=query):
                reply = self.ask(
                    query,
                    topic=topic,
                    roles={
                        "CSV": "include",
                        "2020" if topic.isascii() else "2020 年": "from",
                    },
                )
                self.assertIn("CSV", answer(reply))
                self.assertIn(
                    "period from 2020"
                    if topic.isascii()
                    else "時間從 2020 起",
                    answer(reply),
                )
                self.assertIn(
                    "No dataset" if topic.isascii() else "沒有資料集",
                    answer(reply),
                )

    def test_count_keeps_another_title_year_separate(self):
        for row in self.rows:
            row["temporal"] = {"start": "2019", "end": "2020"}
        self.rows[0]["temporal"] = {"start": None, "end": None}
        self.rows[0]["title_coverage"] = {"start": "2019", "end": "2020"}
        self.rows[1]["temporal"] = {"start": "2023", "end": "2023"}
        self.rows[2]["temporal"] = {"start": None, "end": None}
        self.rows[2]["title_coverage"] = {"start": "2015", "end": "2015"}
        reply = self.ask("2023 年有幾筆資料集？", roles={"1": "include"})
        self.assertIn("有 1 筆資料集符合", answer(reply))
        self.assertIn("另有 1 筆的資訊不足", answer(reply))

    def test_period_and_format_on_a_topic(self):
        for doc in self.bundle.documents:
            doc.update(title="雨量 rainfall", notes="")
        self.rows[2]["temporal"] = {"start": "2015", "end": "2018"}
        for query, topic, period in (
            (
                "How many rainfall datasets since 2019?",
                "rainfall",
                "period from 2019",
            ),
            ("2019 年後有幾筆雨量資料集？", "雨量", "時間從 2019 起"),
        ):
            with self.subTest(query=query):
                reply = self.ask(query, topic=topic, roles={"1": "from"})
                self.assertIn(period, answer(reply))
                self.assertIn(
                    ("4 datasets" if topic.isascii() else "4 筆"),
                    answer(reply),
                )
        for query, topic in (
            ("How many rainfall datasets are CSV?", "rainfall"),
            ("雨量資料集有幾筆是 CSV？", "雨量"),
        ):
            with self.subTest(query=query):
                reply = self.ask(query, topic=topic, roles={"CSV": "include"})
                self.assertIn("CSV", answer(reply))
                self.assertIn(
                    "1 dataset" if topic.isascii() else "1 筆", answer(reply)
                )

    def test_count_in_force_keeps_the_page_and_intersects_filters(self):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _settle

        for doc in self.bundle.documents:
            doc.update(title="雨量 rainfall", notes="")
        for row in self.rows:
            row["resource_declared_formats"].append("ODS")
        self.rows[3]["temporal"] = {"start": "2011", "end": "2011"}
        self.rows[4]["resource_declared_formats"] = ["PDF"]
        shown = [self.bundle.documents[1]["dataset_id"]]
        self.rows[1]["title"] = "Rainfall"
        for query, topic, basis in (
            (
                "How many of those are ODS?",
                "rainfall",
                "“rainfall”, period 2020, format PDF, format ODS",
            ),
            (
                "其中有幾筆是 ODS？",
                "雨量",
                "「雨量」，時間 2020，格式 PDF，格式 ODS",
            ),
        ):
            with self.subTest(query=query):
                state = SearchState.model_validate(
                    {
                        "topic": topic,
                        "time": {"start": "2020", "end": "2020"},
                        "formats": {"include": ["PDF"]},
                    }
                )
                request = TurnRequest(
                    query=query, state=state, previous_dataset_ids=shown
                )
                self.backend.plan = {"kind": "count", "roles": {"ODS": "also"}}
                reply = self.run_turn(**request.model_dump())
                self.assertEqual("catalog_count", reply.reason)
                self.assertEqual(state, reply.state)
                self.assertIsNone(reply.search)
                self.assertIsNone(reply.plan)
                self.assertIn(
                    "2 datasets" if topic.isascii() else "2 筆", answer(reply)
                )
                self.assertIn(basis, answer(reply))
                self.assertIsNone(reply.count_selection)
                session = Session(
                    expires=1, state=state, previous_dataset_ids=tuple(shown)
                )
                _settle(session, reply, request)
                self.assertEqual(state, session.state)
                self.assertEqual(tuple(shown), session.previous_dataset_ids)

    def test_unavailable_place_never_becomes_a_topic_or_total(self):
        for query, topic in (
            ("How many moss datasets are in Japan?", "moss"),
            ("日本有幾筆苔蘚資料集？", "苔蘚"),
        ):
            with self.subTest(query=query):
                reply = self.ask(query, topic=topic, roles={"1": "include"})
                self.assertEqual("clarification_required", reply.status)
                self.assertIn(
                    "can’t count" if topic.isascii() else "無法", answer(reply)
                )

    def test_browse_count_keeps_area_and_names_uncertain_matches(self):
        state = SearchState.model_validate(
            {"browse": True, "place": "county:67000"}
        )
        self.rows[0]["resource_declared_formats"] = [""]
        for query, area, unknown in (
            ("How many of these are CSV?", "Tainan", "1 more"),
            ("其中有幾筆提供 CSV？", "臺南市", "另有 1 筆"),
        ):
            with self.subTest(query=query):
                reply = self.ask(query, state=state, roles={"CSV": "include"})
                self.assertEqual(state.place, reply.state.place)
                self.assertEqual(["CSV"], reply.state.formats.include)
                self.assertIn(area, answer(reply))
                self.assertIn("CSV", answer(reply))
                self.assertIn(unknown, answer(reply))

    def test_only_the_subject_counts_after_a_preferred_place(self):
        titles = [
            "Rainfall",
            "Tainan",
            "臺南市",
            "Rainfall in Tainan",
            "臺南雨量",
        ]
        for doc, title in zip(self.bundle.documents, titles, strict=True):
            doc.update(title=title, notes="")
        self.backend.translation = {"topic_zh": "雨量"}
        self.backend.plan = {
            "kind": "new_search",
            "topic": "rainfall",
            "roles": {"Tainan": "include"},
        }
        search = self.run_turn(query="rainfall preferably in Tainan")
        self.assertEqual("prefer:67000", search.state.place)
        words = search.search_words
        self.assertEqual(["Tainan", "臺南"], words.preferred_place)
        self.assertEqual("rainfall", words.your_words)
        self.assertEqual("雨量", words.translation)
        self.assertEqual([], words.also_looked_for)

        self.backend.plan = {"kind": "count"}
        count = self.run_turn(
            query="How many of these are there?",
            state=search.state,
            previous_search=search.retrieval_text,
        )
        self.assertEqual(
            "3 datasets match: title or description contains "
            "“rainfall” or, in Chinese, “雨量”.",
            answer(count),
        )

    def test_followup_does_not_turn_a_preference_into_a_filter(self):
        for doc in self.bundle.documents:
            doc.update(title="Rainfall", notes="")
        state = SearchState(topic="rainfall", place="prefer:67000")
        reply = self.ask(
            "How many of them are PDF?", state=state, roles={"PDF": "include"}
        )
        self.assertEqual("ok", reply.status)
        self.assertIn("4 datasets", answer(reply))
        self.assertNotIn("Tainan", answer(reply))
        self.assertIsNone(reply.state.place)
        self.assertEqual(["PDF"], reply.state.formats.include)

    def test_count_with_copied_particle_and_format(self):
        for doc in self.bundle.documents:
            doc.update(title="地震", notes="")
        reply = self.ask(
            "有幾筆地震的資料集有 CSV？",
            topic="地震的",
            roles={"CSV": "include"},
        )
        self.assertIn("1 筆", answer(reply))
        self.assertIn("「地震」，格式 CSV", answer(reply))

    def test_count_phrase_variants_keep_the_subject_and_word_edges(self):
        for doc, title in zip(
            self.bundle.documents,
            ("地震", "earthquake", "earthquakes", "earthquakes2", "quakes"),
            strict=True,
        ):
            doc.update(title=title, notes="")
        for topic in ("地震的", "地震相關", "有關地震的"):
            with self.subTest(topic=topic):
                reply = self.ask(f"{topic}資料總共幾筆？", topic=topic)
                self.assertIn("1 筆", answer(reply))
                self.assertIn("「地震」", answer(reply))
        for topic in ("earthquakes", "about earthquakes", "Earthquakes"):
            with self.subTest(topic=topic):
                reply = self.ask(f"How many datasets on {topic}?", topic=topic)
                self.assertIn("2 datasets", answer(reply))
                self.assertIn("“earthquakes”", answer(reply).lower())
                self.assertNotIn("“earthquake”", answer(reply).lower())

    def test_each_part_of_one_form_can_appear_in_either_field(self):
        for doc, title, notes in zip(
            self.bundle.documents,
            (
                "都市花園",
                "養蜂",
                "River monitoring",
                "quality",
                "water quality",
            ),
            ("養蜂", "", "water quality", "rivers", "riverbed"),
            strict=True,
        ):
            doc.update(title=title, notes=notes)
        for topic, count in (
            ("「養蜂」 都市", 1),
            ('"water quality" rivers', 1),
            ("養蜂資料", 2),
        ):
            with self.subTest(topic=topic):
                reply = self.ask(
                    f"How many {topic} datasets?", topic=topic, locale="en"
                )
                self.assertTrue(
                    answer(reply).startswith(str(count)), answer(reply)
                )
        reply = self.ask(
            "How many of these?", state=SearchState(topic="養蜂 都市")
        )
        self.assertIn("1 dataset matches:", answer(reply))

    def test_count_displays_the_words_as_written(self):
        for word in ("beaches", "Texas", "mosquitoes"):
            reply = self.ask(f"How many {word} datasets?", topic=word)
            self.assertIn(f"“{word}”", answer(reply))
            self.assertNotIn(f"“{word[:-1]}”", answer(reply))

    def test_count_keeps_names_and_inside_words(self):
        for doc in self.bundle.documents:
            doc.update(title="地震", notes="housing price")
        for topic in (
            "地震風險",
            "地震的歷史",
            "housing prices index",
            "aboutness",
            "business",
        ):
            with self.subTest(topic=topic):
                reply = self.ask(
                    f"How many {topic} datasets?", topic=topic, locale="en"
                )
                self.assertIn("No dataset matches", answer(reply))

    def test_new_subject_counts_and_opens_only_its_own_matches(self):
        self._titles(["潮汐 tides foxes", "海岸 coast", "潮汐 tides foxes"])
        for saved, query, topic, basis in (
            ("海岸", "有幾筆潮汐資料？", "潮汐", "「潮汐」"),
            ("coast", "How many tide datasets?", "tide", "“tide”"),
            ("coast", "How many datasets about foxes?", "foxes", "“foxes”"),
            ("海岸", "有幾筆潮汐資料是 CSV？", "潮汐", "「潮汐」"),
            ("coast", "How many CSV datasets on tides?", "tides", "“tides”"),
        ):
            with self.subTest(query=query):
                state = SearchState(topic=saved, formats={"include": ["PDF"]})
                roles = {"1": "only"} if "CSV" in query else {}
                reply = self.ask(query, topic=topic, state=state, roles=roles)
                self.assertEqual(topic, reply.state.topic)
                self.assertIn(basis, answer(reply))
                self.assertNotIn("PDF", answer(reply))
                self.assertEqual(bool(roles), "CSV" in answer(reply))
                indices = [2] if roles else [0, 2]
                self.assertIn(str(len(indices)), answer(reply))
                page = (
                    self.expand_count(reply)
                    if reply.search.more_relevant
                    else reply
                )
                self.assertCountEqual(
                    [self.bundle.documents[i]["dataset_id"] for i in indices],
                    [card.dataset_id for card in page.search.cards],
                )

    def test_followup_scope_compares_whole_subjects(self):
        for saved, query, topic, within in (
            ("河川水質監測", "有幾筆水質資料？", "水質", False),
            ("river tides", "How many tide datasets?", "tide", False),
            ("水質", "河川水質有幾筆？", "河川水質", False),
            ("tides", "How many river tides datasets?", "river tides", False),
            ("水質", "有幾筆水質資料集？", "水質資料集", True),
            ("tides", "How many tides datasets?", "tides datasets", True),
            ("潮汐", "有幾筆潮汐資料？", "潮汐", True),
            ("coast", "How many datasets about tides?", "tide", False),
            ("海岸", "臺南有幾筆潮汐資料？", "潮汐", False),
            ("潮汐", "那 2023 年有幾筆？", None, True),
            ("tides", "How many in 2023?", None, True),
            ("潮汐", "其中有幾筆潮汐資料？", "潮汐", True),
            ("tides", "How many of these are tide datasets?", "tide", True),
        ):
            with self.subTest(query=query):
                state = SearchState(topic=saved, formats={"include": ["PDF"]})
                filtered = "2023" in query or "臺南" in query
                roles = {"1": "include"} if filtered else {}
                reply = self.ask(query, topic=topic, state=state, roles=roles)
                if reply.search:
                    self.assertEqual(within, bool(reply.state.formats))
                self.assertEqual(within, "PDF" in answer(reply))
                for word in (saved if within else topic).split():
                    self.assertIn(word, answer(reply))

    def test_a_count_can_return_to_an_earlier_search(self):
        self._titles(["濕地 wetland", "風速", "濕地 wetland", "", "濕地 鳥類"])
        wind = SearchState(topic="風速", formats={"include": ["XLSX"]})
        for topic, query, roles, found in (
            ("濕地", "濕地那次有幾筆", {}, 3),
            ("濕地", "回到濕地，有幾筆是 CSV？", {"1": "only"}, 1),
            ("wetland", "Back to the wetlands, how many datasets?", {}, 2),
        ):
            with self.subTest(query=query):
                earlier = SearchState(topic=topic)
                reply = self.ask(
                    query,
                    roles=roles,
                    state=wind,
                    earlier_searches=[earlier],
                    back_to=1,
                )
                self.assertEqual(topic, reply.state.topic)
                self.assertNotIn("XLSX", str(reply.state))
                self.assertIn(str(found), answer(reply))
                self.assertNotIn("風速", answer(reply))

    def test_a_return_leaves_the_count_on_the_page_behind(self):
        """Its words and its filters belong to the search in force."""
        self._titles(["rainfall", "", "otters"])
        rain = self.ask("How many rainfall PDF datasets?", topic="rainfall")
        self.assertIn("rainfall", rain.count_selection.forms)
        reply = self.ask(
            "how many were in the otter search",
            state=rain.state,
            previous_count=rain.count_selection,
            earlier_searches=[
                SearchState(topic="otters", formats={"include": ["CSV"]})
            ],
            back_to=1,
        )
        self.assertIn("1 dataset matches", answer(reply))
        self.assertNotIn("rainfall", answer(reply))
        self.assertEqual("otters", reply.state.topic)
        self.assertEqual(["CSV"], reply.state.formats.include)
        self.assertEqual("otters", reply.count_selection.forms[0])

    def test_a_count_with_an_open_role_still_brings_the_search_back(self):
        otters = SearchState(topic="水獺", formats={"include": ["CSV"]})
        self.backend.plan = {
            "kind": "count",
            "topic": None,
            "back_to": 1,
            "roles": {"1": "unsure"},
        }
        reply = self.run_turn(
            query="水獺那次有幾筆跟 2020 年有關",
            state=SearchState(topic="風速"),
            earlier_searches=[otters],
        )
        self.assertEqual(otters, reply.state)
        self.assertEqual("未套用的條件：2020 年。", reply.notices[0])

    def test_words_beside_a_return_are_searched_and_not_counted(self):
        """The filters of the earlier search stay, unlike in a new count."""
        earlier = SearchState(topic="濕地", formats={"include": ["PDF"]})
        for query, topic, subject in (
            ("濕地那次有幾筆講鳥類", "鳥類", "濕地 鳥類"),
            ("濕地鳥類資料集有幾筆？", "濕地鳥類", "濕地鳥類"),
        ):
            with self.subTest(query=query):
                self.backend.plan = {
                    "kind": "count",
                    "topic": topic,
                    "back_to": 1,
                }
                reply = self.run_turn(
                    query=query,
                    state=SearchState(topic="風速"),
                    earlier_searches=[earlier],
                )
                self.assertEqual(subject, reply.state.topic)
                self.assertEqual("refine", reply.plan.action)
                self.assertEqual(["PDF"], reply.state.formats.include)

    def test_references_and_values_cannot_start_an_independent_count(self):
        state = SearchState(topic="rain", formats={"include": ["PDF"]})
        read = MessageReading(state, (), False)
        for query, topic in (
            ("其中有幾筆海岸資料？", "海岸"),
            ("這些有幾筆海岸資料？", "海岸"),
            ("裡面有幾筆海岸資料？", "海岸"),
            ("How many of these are coast datasets?", "coast"),
            ("How many of them are coast datasets?", "coast"),
            ("How many coast datasets among them?", "coast"),
            ("How many stations are in this dataset?", "stations"),
            ("資料裡有幾個測站？", "測站"),
            ("搜尋結果中有幾筆海岸資料？", "海岸"),
            ("這十筆有幾筆是海岸資料？", "海岸"),
            ("加上海岸有幾筆？", "海岸"),
            ("那海岸資料有幾筆？", "海岸"),
            ("How many coast datasets are in these results?", "coast"),
            ("If I add coast, how many datasets are left?", "coast"),
            ("How many data points are in the coast dataset?", "coast"),
            ("這個資料集有幾筆觀測值？", "觀測值"),
            ("有幾筆觀測值？", "觀測值"),
            ("有幾筆資料？", "資料"),
            ('How many datasets about "rains"?', "rains"),
        ):
            with self.subTest(query=query):
                request = TurnRequest(query=query, state=state)
                plan = Reply("count", topic=topic)
                self.assertIsNone(count_scope(request, read, plan))

    def test_independent_count_replaces_current_search(self):
        state = SearchState(topic="rain", formats={"include": ["CSV"]})
        for row in self.bundle.documents:
            row.update(title="Earthquake", notes="")
        # With a place and a period, the question is complete, even about the
        # subject of the page.
        for shown in (state, state.model_copy(update={"topic": "earthquake"})):
            reply = self.ask(
                "How many earthquake datasets in Tainan in 2020?",
                topic="earthquake",
                state=shown,
                roles={"1": "include", "2": "include"},
            )
            self.assertIn("4 datasets", answer(reply))
            self.assertIn("Tainan", answer(reply))
            self.assertIn("2020", answer(reply))
            self.assertNotIn("CSV", answer(reply))
            self.assertEqual("earthquake", reply.state.topic)
            self.assertIsNone(reply.state.formats)
        self.backend.plan = {"kind": "count"}
        reply = self.run_turn(
            query="How many datasets are in the whole catalog?", state=state
        )
        self.assertEqual("The catalog has 5 datasets.", reply.followup_notice)
        self.assertEqual(SearchState(browse=True), reply.state)

    def test_refused_subject_is_never_counted(self):
        for query, topic, hint in (
            ("How many of these are not rain?", "rain", "new search"),
            ("這些有幾筆不是雨量？", "雨量", "開始新搜尋"),
        ):
            state = SearchState(topic=topic, formats={"include": ["PDF"]})
            for copied in (None, topic):
                with self.subTest(query=query, copied=copied):
                    reply = self.ask(query, topic=copied, state=state)
                    self.assertEqual("clarification_required", reply.status)
                    self.assertIn(topic, answer(reply))
                    self.assertIn(hint, answer(reply))

        for query, topic in (
            ("不要潮汐，有幾筆資料？", "潮汐"),
            ("Not tides. How many datasets?", "tides"),
        ):
            with self.subTest(query=query):
                state = SearchState(topic="rain", formats={"include": ["PDF"]})
                reply = self.ask(query, topic=topic, state=state)
                self.assertEqual("clarification_required", reply.status)
                self.assertEqual(state, reply.state)

    def test_signed_format_is_an_additional_test(self):
        state = SearchState(topic="rain", formats={"include": ["PDF"]})
        for doc in self.bundle.documents:
            doc.update(title="Rain", notes="")
        self.rows[0]["resource_declared_formats"].append("CSV")
        plain = self.ask(
            "How many of these have CSV?", state=state, roles={"CSV": "also"}
        )
        for role in ("only", "also"):
            with self.subTest(role=role):
                reply = self.ask(
                    "How many of these have format:CSV?",
                    state=state,
                    roles={"1": role},
                )
                self.assertIn("1 dataset matches:", answer(reply))
                self.assertIn("format PDF, format CSV", answer(reply))
                self.assertEqual(answer(plain), answer(reply))

    def test_scope_refuses_unbounded_or_record_specific_inputs(self):
        request = TurnRequest(query="How many datasets?")
        read = MessageReading(request.state, (), False)
        plan = Reply("count")
        self.assertIsNotNone(count_scope(request, read, plan))
        with self.subTest("record question"):
            self.assertIsNone(
                count_scope(
                    request.model_copy(
                        update={"record_question": "Which file?"}
                    ),
                    read,
                    plan,
                )
            )
        with self.subTest("shown without a search"):
            self.assertIsNone(
                count_scope(
                    request.model_copy(
                        update={
                            "previous_dataset_ids": [
                                self.bundle.documents[0]["dataset_id"]
                            ]
                        }
                    ),
                    read,
                    plan,
                )
            )
        mentions = (Mention("formats", "PDF", ("PDF",)),) * (MAX_MENTIONS + 1)
        roles = {str(n): "include" for n in range(1, MAX_MENTIONS + 1)}
        with self.subTest("extra condition"):
            self.assertIsNone(
                count_scope(
                    request,
                    read._replace(condition_mentions=mentions),
                    Reply("count", roles=roles),
                )
            )

    def test_count_with_a_place_in_both_fields_keeps_subject_and_year(self):
        for query, place, subject, area in (
            (
                "how many of these are from Pingtung County?",
                "Pingtung County",
                "river discharge",
                "Pingtung",
            ),
            (
                "how many are from Taichung City?",
                "Taichung City",
                "river discharge",
                "Taichung",
            ),
            ("其中有幾筆來自屏東縣？", "屏東縣", "河川流量", "屏東縣"),
        ):
            state = SearchState.model_validate(
                {"topic": subject, "time": {"start": "2015", "end": "2015"}}
            )
            for topic in (None, subject, place, place.split()[0]):
                with self.subTest(query=query, topic=topic):
                    reply = self.ask(
                        query, topic=topic, state=state, roles={"1": "include"}
                    )
                    self.assertEqual("ok", reply.status)
                    self.assertEqual(state.time, reply.state.time)
                    if reply.search:
                        self.assertTrue(reply.state.place)
                    for phrase in (*subject.split(), "2015", area):
                        self.assertIn(phrase, answer(reply))

    def test_counts_in_the_reviews_stay_counts(self):
        for query, topic in (
            ("How many surveys?", "surveys"),
            ("How many surveys do we have?", "surveys"),
            ("How many surveys mention eels?", "eels"),
            ("How many studies mention eels?", "eels"),
            ("How many maps are available?", "maps"),
            ("How many surveys can I download?", "surveys"),
            ("How many reports are available?", "reports"),
            ("How many photos are available?", "photos"),
            ("How many projects are available?", "projects"),
            ("How many articles are available?", "articles"),
            ("How many surveys about eels?", "eels"),
            ("How many counties have rainfall data?", "rainfall"),
            ("How many lakes are there in Taiwan?", "lakes"),
            ("How many “herons” are there?", "herons"),
            ("How many surveys titled “Bird Watch”?", "Bird Watch"),
            ("How many herons are there?", "herons"),
            ("How much rain fell?", "rain"),
            ("How many fish are caught?", "fish"),
            ("How many owls did volunteers record?", "owls"),
            ("有多少人口普查？", "人口普查"),
            ("有幾次調查提到白鷺鷥？", "白鷺鷥"),
            ("幾個機關發布水質", "水質"),
            ("有幾隻水鳥的調查？", "水鳥的調查"),
            ("有幾筆「幾隻水鳥」的資料集？", "幾隻水鳥"),
        ):
            with self.subTest(query=query):
                self.assertEqual("ok", self.ask(query, topic=topic).status)

    def test_place_spellings_in_a_follow_up_keep_the_count(self):
        state = SearchState(topic="水鳥")
        for place in ("臺南", "台南", "臺南市", "臺北"):
            with self.subTest(place=place):
                reply = self.ask(f"有幾{place}的", state=state)
                self.assertEqual("ok", reply.status)
                self.assertEqual(state, reply.state)

    def test_two_places_still_refuse_a_count_of_surveys(self):
        reply = self.ask(
            "How many surveys in Tainan and Taipei?", topic="surveys"
        )
        self.assertEqual("clarification_required", reply.status)

    def test_follow_ups_keep_the_page_and_record_refusals(self):
        state = SearchState.model_validate(
            {
                "topic": "水鳥",
                "time": {"start": "2011", "end": "2013"},
                "formats": {"include": ["CSV"]},
            }
        )
        for query in ("How many mention eels?", "有幾隻白鷺鷥？"):
            with self.subTest(query=query):
                self.backend.calls.clear()
                self.backend.plan = {"kind": "count", "topic": "eels"}
                reply = self.run_turn(query=query, state=state)
                self.assertEqual(reply.state.updated({"topic": "水鳥"}), state)
                self.assertTrue(reply.search.cards)
                self.assertEqual(
                    1,
                    sum(
                        op == "conversation_plan"
                        for op, *_ in self.backend.calls
                    ),
                )
        reply = self.ask(
            "How many surveys?",
            state=SearchState(topic="surveys"),
            topic="surveys",
        )
        self.assertEqual("ok", reply.status)
        reply = self.ask(
            "How many herons did the second one find?",
            state=state,
            topic="herons",
        )
        self.assertEqual("clarification_required", reply.status)
        self.assertEqual(state, reply.state)
        reply = self.ask(
            "How many herons did the survey find in Tainan in 2020?",
            record_question="Which one?",
            topic="herons",
        )
        self.assertEqual("clarification_required", reply.status)

    def test_a_number_without_a_count_subject_searches_the_question(self):
        for query, locale in (
            ("How many people live in Tainan", "en"),
            ("台南有多少人口？", "zh-TW"),
        ):
            with self.subTest(query=query):
                self.backend.plan = count_once(roles={"1": "include"})
                self.backend.calls.clear()
                reply = self.run_turn(query=query, locale=locale)
                self.assertEqual("degraded", reply.status)
                self.assertEqual(SearchState(topic=query), reply.state)
                self.assertTrue(reply.search.cards)
                self.assertEqual(
                    normalize_query(query), self.backend.calls[3][1]["query"]
                )
                self.assertIn(
                    "search" if locale == "en" else "搜尋", answer(reply)
                )
                self.assertIn(
                    "count" if locale == "en" else "統計", answer(reply)
                )
                self.assertEqual(
                    [
                        "scope",
                        "conversation_plan",
                        "conversation_plan",
                        "retrieve",
                    ],
                    [op for op, *_ in self.backend.calls],
                )

    # Remove after 2027-03-31, with the outcome "search_words".
    def test_an_older_flow_searches_the_question_too(self):
        flow = yaml.safe_load(DEFAULT.read_bytes())["message"]
        [count] = [row for row in flow if row.get("id") == "count"]
        count["next"] = {"answered": "end", "search_words": "plain"}
        self.engine.extensions = replace(
            self.engine.extensions, steps=prepare(flow, MessagePiece)
        )
        self.test_a_number_without_a_count_subject_searches_the_question()

    def test_a_lost_subject_searches_with_the_filters_in_force(self):
        from depositarai.website_backend.sessions import Session
        from depositarai.website_backend.turn import _settle

        state = SearchState.model_validate(
            {
                "topic": "水鳥",
                "time": {"start": "2015", "end": "2015"},
                "formats": {"include": ["PDF"]},
                "place": "county:67000",
            }
        )
        for query, topic, locale in (
            ("潮汐呢？", None, "zh-TW"),
            ("潮汐呢？", "水鳥", "zh-TW"),
            ("How about tides?", "tides", "en"),
            ("How many stations are there?", "stations", "en"),
            ("有幾個測站？", "測站", "zh-TW"),
            ("How many datasets about foxes?", "fox nests", "en"),
            ("有幾筆潮汐資料？", "潮汐預報", "zh-TW"),
            ("How many datasets about foxes?", None, "en"),
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                self.backend.plan = {"kind": "count", "topic": topic}
                request = TurnRequest(query=query, state=state, locale=locale)
                reply = self.run_turn(**request.model_dump())
                self.assertEqual("ok", reply.status)
                self.assertTrue(reply.search.cards)
                self.assertEqual(
                    normalize_query(query), self.backend.calls[2][1]["query"]
                )
                self.assertIn(request.query, reply.state.topic)
                self.assertEqual(state, reply.state.updated({"topic": "水鳥"}))
                self.assertEqual(reply.state, reply.plan.apply(state))
                self.assertIn(
                    "count" if locale == "en" else "統計",
                    reply.followup_notice,
                )
                self.assertEqual(
                    [
                        "scope",
                        "conversation_plan",
                        "retrieve",
                        "condition_states",
                    ],
                    [op for op, *_ in self.backend.calls],
                )
                conditions = self.backend.calls[-1][1]["conditions"]
                self.assertEqual("2015-01-01", conditions["time"]["start"])
                self.assertEqual(["PDF"], conditions["formats"]["include"])
                self.assertEqual(state.place, conditions["place"])
                session = Session(expires=1, state=state)
                _settle(session, reply, request)
                self.assertEqual(reply.state, session.state)
                self.assertTrue(session.previous_dataset_ids)

    def test_failed_count_search_keeps_the_page(self):
        state = SearchState(topic="rain", formats={"include": ["PDF"]})
        self.backend.plan = {"kind": "count"}
        self.backend.fail = "condition_states"
        reply = self.run_turn(query="How about tides?", state=state)
        self.assertEqual("unavailable", reply.status)
        self.assertEqual(state, reply.state)
        self.assertIsNone(reply.plan)
        self.assertIsNone(reply.search)

    def test_a_missing_subject_never_becomes_a_total(self):
        for query, topic in (
            ("How many datasets mention water?", "water quality"),
            ("How many datasets about rain?", None),
            ("有幾筆雨量資料集？", None),
            ("How many people live in Tainan?", "Tainan"),
            ("台南有多少人口？", "台南"),
            ("How many people live in Tainan?", "people live"),
            ("台南有多少人口？", "人口"),
        ):
            with self.subTest(query=query, topic=topic):
                self.backend.plan = count_once(topic)
                reply = self.run_turn(query=query)
                self.assertTrue(reply.search.cards)
                self.assertEqual(SearchState(topic=query), reply.state)

    def test_a_count_cannot_replace_a_record(self):
        state = SearchState(topic="water")
        reply = self.ask(
            "How many files does the first dataset have?", state=state
        )
        self.assertEqual("clarification_required", reply.status)
        self.assertEqual(state, reply.state)

    def test_copied_place_does_not_start_an_independent_count(self):
        state = SearchState(topic="rain", formats={"include": ["CSV"]})
        reply = self.ask(
            "How many of these are in Tainan in 2020?",
            topic="Tainan",
            state=state,
            roles={"1": "include", "2": "include"},
        )
        self.assertIn("rain", answer(reply))
        self.assertIn("CSV", answer(reply))
        self.assertIn("Tainan", answer(reply))
        self.assertIn("2020", answer(reply))

    def test_a_missing_topic_does_not_hide_a_refusal(self):
        state = SearchState(topic="rain")
        for query, roles in (
            ("How many are not rain in Tainan?", {"1": "unsure"}),
            (
                "How many in Tainan and Taipei?",
                {"1": "include", "2": "include"},
            ),
        ):
            with self.subTest(query=query):
                reply = self.ask(query, state=state, roles=roles)
                self.assertEqual("clarification_required", reply.status)
                self.assertEqual(state, reply.state)

    def test_count_refuses_alternative_bounds_and_negated_bound(self):
        for query, roles in (
            ("How many before:2014 OR after:2010?", ["until", "from"]),
            ("How many after:2010 OR before:2014?", ["from", "until"]),
            ("有幾筆 before:2014 或 after:2010？", ["until", "from"]),
            ("有幾筆不是 before:2014？", ["exclude"]),
        ):
            with self.subTest(query=query):
                numbered = {str(n): role for n, role in enumerate(roles, 1)}
                self.backend.plan = count_once(roles=numbered)
                self.backend.calls.clear()
                reply = self.run_turn(query=query)
                self.assertEqual("clarification_required", reply.status)
                self.assertEqual("catalog_count", reply.reason)
                self.assertTrue(answer(reply))
                calls = [op for op, *_ in self.backend.calls]
                self.assertEqual(2, calls.count("conversation_plan"))

    def test_count_requires_both_formats_with_or_without_labels(self):
        for query in (
            "How many have both PDF and CSV?",
            "How many have both format:PDF and format:CSV?",
            "有幾筆同時有格式:PDF 和格式:CSV？",
        ):
            with self.subTest(query=query):
                reply = self.ask(
                    query, roles={"1": "include", "2": "include"}, locale="en"
                )
                self.assertEqual("ok", reply.status)
                self.assertIn("No dataset matches", answer(reply))
                self.assertIn("PDF and CSV", answer(reply))

    def test_count_handles_formats_but_refuses_two_places(self):
        reply = self.ask(
            "How many datasets have CSV or PDF?",
            roles={"CSV": "include", "PDF": "include"},
        )
        self.assertIn("5 datasets match: format CSV / PDF.", answer(reply))
        reply = self.ask("有幾筆不是 PDF 的資料集？", roles={"PDF": "exclude"})
        self.assertIn("1 筆", answer(reply))
        self.assertIn("格式不含 PDF", answer(reply))
        for query in (
            "台南和台北有幾筆資料集？",
            "How many datasets in Tainan and Taipei?",
        ):
            with self.subTest(query=query):
                reply = self.ask(query, roles={"1": "include", "2": "include"})
                self.assertEqual("clarification_required", reply.status)

    def test_publisher_beside_a_format_is_never_dropped(self):
        self.rows[2]["publisher"] = ["Bay Lab"]
        self.bundle.documents[2]["organization_id"] = "bay"
        self.engine.search.facets.bundle = replace(self.bundle)
        for name, tail in (("Bay Lab", "CSV only"), ("East Lab", "and CSV")):
            with self.subTest(name=name):
                query = f"How many datasets published by {name} {tail}?"
                self.backend.plan = count_once()
                reply = self.run_turn(query=query)
                if name == "Bay Lab":
                    self.assertIn("Bay Lab", answer(reply))
                    self.assertIn("1 dataset matches: ", answer(reply))
                else:
                    self.assertEqual("clarification_required", reply.status)
                    self.assertNotIn("dataset matches", answer(reply))
                    self.assertIn(name, answer(reply))

    def test_unsettled_format_does_not_become_a_catalog_total(self):
        self.backend.plan = count_once(roles={"CSV": "unsure"})
        reply = self.run_turn(query="How many datasets have a CSV file?")
        self.assertEqual("degraded", reply.status)
        self.assertTrue(reply.search.cards)
        self.assertIsNone(reply.state.formats)

    def test_the_model_cannot_supply_the_number(self):
        self.backend.plan = {
            "kind": "count",
            "total": 9000,
            "outside_schema": True,
        }
        reply = self.run_turn(query="How many datasets are there?")
        self.assertEqual("degraded", reply.status)
        self.assertNotIn("9000", answer(reply))

    def test_withdrawal_change_invalidates_the_whole_answer(self):
        with patch(
            f"{BROWSE}.withdrawals",
            side_effect=[
                SimpleNamespace(ids=set()),
                SimpleNamespace(ids={self.bundle.documents[0]["dataset_id"]}),
            ],
        ):
            self.backend.plan = {"kind": "count"}
            reply = self.run_turn(query="How many datasets?")
        self.assertEqual("unavailable", reply.status)
        self.assertIsNone(reply.search)
        self.assertIn("verify", answer(reply))
        self.assertIn("try again", answer(reply))

    def test_new_questions_keep_their_catalog_scope(self):
        reply = self.ask("How many datasets are about rivers?", topic="rivers")
        self.assertEqual("ok", reply.status)
        self.backend.plan = {"kind": "new_search", "topic": "rivers"}
        reply = self.run_turn(query="How many files do you have about rivers?")
        self.assertIsNotNone(reply.search)
        self.assertEqual("new_search", reply.plan.action)

    def test_search_and_question_about_values_stay_searches(self):
        for query, topic in (
            ("Find water datasets", "water"),
            ("How many lakes are there?", "lakes"),
        ):
            self.backend.plan = {"kind": "new_search", "topic": topic}
            reply = self.run_turn(query=query)
            self.assertIsNotNone(reply.search)
            self.assertEqual("new_search", reply.plan.action)
