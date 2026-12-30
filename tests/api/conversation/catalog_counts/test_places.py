"""Check which places restrict counts and which only affect ranking."""

import json
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.conversation.wire.types import SearchState
from tests.api.conversation.fixtures.catalog_counts import (
    BROWSE,
    CatalogCase,
    answer,
    count_once,
)


class CatalogQuestions(CatalogCase):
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
        self.assertIn("無法計算筆數", answer(reply))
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
                "near Nantou (Nantou / Changhua / ",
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

    def test_an_english_count_names_areas_like_the_english_page(self):
        near = "near Tainan (Tainan / Chiayi County / Kaohsiung)"
        south = "Chiayi City / Chiayi County / Tainan / Kaohsiung / Pingtung"
        for place, name in (
            ("in Tainan City", "Tainan"),
            ("near Tainan", near),
            ("in southern Taiwan", south),
            ("within 10 km of 23.0, 120.2", "within 10 km of 120.2, 23"),
            (
                "within 80 km of 23.0, 120.2",
                "within 50 km of 120.2, 23 (the search limit)",
            ),
        ):
            with self.subTest(place=place):
                reply = self.ask(
                    f"How many datasets {place}?", roles={"1": "include"}
                )
                self.assertIn(f": {name}.", answer(reply))

    def test_a_count_names_the_area_that_is_on_the_map(self):
        for place, names in (
            (
                "radius:121.5644680,25.0339640,0.001000",
                (
                    "座標 121.564468, 25.033964 周圍 0.001 公里",
                    "within 0.001 km of 121.564468, 25.033964",
                ),
            ),
            (
                "bbox:120.0000000,22.0000000,121.0000000,24.0000000",
                ("地圖框選", "map selection"),
            ),
        ):
            state = SearchState(browse=True).with_place(place)
            questions = ("其中有幾筆？", "How many of these are there?")
            for question, name in zip(questions, names, strict=True):
                with (
                    self.subTest(name=name),
                    patch(f"{BROWSE}.area_members", return_value=frozenset()),
                ):
                    reply = self.ask(question, state=state)
                    self.assertIn(name, answer(reply))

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
        self.assertIn("1 dataset matches: 淡水區, New Taipei.", answer(count))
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

    def test_unavailable_place_never_becomes_a_topic_or_total(self):
        for query, topic in (
            ("How many moss datasets are in Japan?", "moss"),
            ("日本有幾筆苔蘚資料集？", "苔蘚"),
        ):
            with self.subTest(query=query):
                reply = self.ask(query, topic=topic, roles={"1": "include"})
                self.assertEqual("clarification_required", reply.status)
                self.assertIn(
                    "can’t be counted" if topic.isascii() else "無法",
                    answer(reply),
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

    def test_place_spellings_in_a_follow_up_keep_the_count(self):
        state = SearchState(topic="水鳥")
        for place in ("臺南", "台南", "臺南市", "臺北"):
            with self.subTest(place=place):
                reply = self.ask(f"有幾{place}的", state=state)
                self.assertEqual("ok", reply.status)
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
