"""Check when the planner offers counts and when it searches instead."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from depositarai.api.conversation.agents.load import DEFAULT
from depositarai.api.conversation.catalog_counts import count_scope
from depositarai.api.conversation.context import TURN_DEADLINE_S, TurnContext
from depositarai.api.conversation.flow import MessagePiece, prepare
from depositarai.api.conversation.message import Judged, MessageReading
from depositarai.api.conversation.planning import (
    CountCatalog,
    PlannerDecision,
)
from depositarai.api.conversation.turn.mention_parts import (
    MAX_MENTIONS,
    Mention,
)
from depositarai.api.conversation.turn.reply import Reply
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.shared.stages import capture_stages
from depositarai.catalog.query import normalize_query
from tests.api.conversation.fixtures.catalog_counts import (
    CatalogCase,
    answer,
    count_once,
)


class CatalogQuestions(CatalogCase):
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

    def test_two_places_still_refuse_a_count_of_surveys(self):
        reply = self.ask(
            "How many surveys in Tainan and Taipei?", topic="surveys"
        )
        self.assertEqual("clarification_required", reply.status)
        unsure = self.ask(
            "How many datasets in Tainan and Taipei?",
            roles={"1": "include", "2": "unsure"},
        )
        self.assertEqual("clarification_required", unsure.status)
        self.assertIn("Taipei", answer(unsure))
        self.assertNotIn("Tainan", answer(unsure))

    def test_the_trace_says_if_a_question_was_counted(self):
        for query, action in (
            ("How many CSV datasets?", "catalog_count"),
            ("How many surveys in Tainan and Taipei?", "clarify"),
        ):
            with self.subTest(query=query):
                with capture_stages(True) as trace:
                    self.ask(query, topic=None, roles={"1": "include"})
                self.assertEqual(action, trace.planning["Check"]["action"])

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
