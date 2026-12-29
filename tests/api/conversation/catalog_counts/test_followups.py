"""Check how subsequent counts reuse, replace or restore a search."""

import asyncio
from dataclasses import replace

from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from tests.api.conversation.fixtures.catalog_counts import CatalogCase, answer


class CatalogQuestions(CatalogCase):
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
