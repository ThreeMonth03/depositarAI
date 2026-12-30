"""Check that a name that is only a word changes nothing about a turn."""

from unittest.mock import patch

from depositarai.api.conversation import planning
from depositarai.api.shared.backend import BackendFailure
from depositarai.catalog.bundle import CatalogBundle

from . import fixtures
from .fixtures import WATERBIRDS, PlannerHTTPCase, PlanningCase

TAINAN = {"topic": "水鳥", "place": "county:67000"}


class BareNameTests(PlannerHTTPCase):
    def test_a_new_subject_keeps_the_filters(self):
        for role in ("topic", "unsure", "include"):
            value, _ = self.planned_turn(
                "那中文教學呢",
                {
                    "kind": "new_search",
                    "topic": "中文教學",
                    "roles": {"中文": role},
                },
                state=TAINAN,
            )
            state = value["state"]
            self.assertEqual("中文教學", state["topic"])
            self.assertEqual("county:67000", state["place"])
            self.assertNotIn("language", state)
            self.assertEqual([], value["notices"])

    def test_a_name_that_nothing_uses_gets_a_notice(self):
        for query, reply, calls in (
            ("那冰川呢，中文的", {"topic": "冰川"}, 1),
            # The name can be the subject, so the planner reads it again.
            ("中文還是英文", {}, 2),
        ):
            roles = {
                name: "unsure" for name in ("中文", "英文") if name in query
            }
            plan = {"kind": "refine", "roles": roles, **reply}
            value, asked = self.planned_turn(
                query, *[plan] * calls, state=TAINAN
            )
            self.assertEqual(calls, len(asked))
            self.assertNotIn("language", value["state"])
            self.assertEqual("county:67000", value["state"]["place"])
            self.assertIn("中文", "".join(value["notices"]))

    def test_a_name_in_the_subject_can_also_be_refused(self):
        query = "中文的歷史，不要中文的"
        for first in ("topic", "include"):
            plan = {"kind": "new_search", "topic": "中文的歷史"}
            value, _ = self.planned_turn(
                query, {**plan, "roles": {"1": first, "2": "exclude"}}
            )
            self.assertEqual("中文的歷史", value["state"]["topic"])
            self.assertEqual(["zho"], value["state"]["language"]["exclude"])
            self.assertEqual([], value["notices"])
            value, _ = self.planned_turn(
                query, {**plan, "roles": {"1": first, "2": "unsure"}}
            )
            self.assertNotIn("language", value["state"])
            self.assertIn("未套用的條件：中文。", value["notices"])

    def test_a_notice_is_only_for_a_name_that_is_no_filter(self):
        for query, languages, notice in (
            ("回到冰川，中文的", {"include": ["zho"]}, False),
            ("回到冰川，中文的", {"include": ["zho", "eng"]}, True),
            ("回到冰川，中文的", {"exclude": ["zho"]}, True),
            ("回到冰川，不要中文的", {"exclude": ["zho"]}, False),
            ("回到冰川，不要中文的", {"include": ["zho"]}, True),
        ):
            earlier = {"topic": "冰川", "language": languages}
            plan = {
                "kind": "refine",
                "back_to": 1,
                "roles": {"中文": "unsure"},
            }
            value, _ = self.planned_turn(
                query, plan, earlier_searches=[earlier]
            )
            for side, codes in languages.items():
                self.assertEqual(codes, value["state"]["language"][side])
            self.assertEqual(
                ["未套用的條件：中文。"] if notice else [], value["notices"]
            )

    def test_a_name_in_the_old_subject_can_become_a_filter(self):
        value, _ = self.planned_turn(
            "中文的教材",
            {"kind": "refine", "topic": "教材", "roles": {"中文": "include"}},
            state={"topic": "中文教學"},
        )
        self.assertEqual(["zho"], value["state"]["language"]["include"])
        self.assertEqual("中文教學 教材", value["state"]["topic"])

    def test_an_overlooked_subject_gets_a_second_try(self):
        value, asked = self.planned_turn(
            "改看英文教材好了",
            {"kind": "refine", "roles": {"英文": "unsure"}},
            {
                "kind": "new_search",
                "topic": "英文教材",
                "roles": {"英文": "topic"},
            },
        )
        self.assertEqual(2, len(asked))
        self.assertEqual("英文教材", value["state"]["topic"])

    def test_a_first_search_without_a_subject_gets_a_second_try(self):
        for query in ("中文教材", "英文還是中文"):
            names = {
                name: "topic" for name in ("英文", "中文") if name in query
            }
            plan = {"kind": "new_search", "roles": names}
            value, asked = self.planned_turn(
                query, plan, {**plan, "topic": query}, state={}, shown=()
            )
            self.assertEqual(2, len(asked))
            self.assertEqual(query, value["state"]["topic"])

    def test_a_question_about_files_still_reaches_the_files(self):
        failure = BackendFailure("no file here")
        for role in ("topic", "unsure"):
            plan = {"kind": "refine", "roles": {"英文": role}}
            with patch.object(
                planning, "answer_record_question", side_effect=failure
            ) as answer:
                self.planned_turn("這些檔案裡有英文欄位嗎", plan, plan)
            answer.assert_called_once()

    def test_a_language_that_is_wanted_becomes_a_filter(self):
        value, _ = self.planned_turn(
            "改成英文版",
            {"kind": "refine", "roles": {"英文": "only"}},
        )
        self.assertEqual(["eng"], value["state"]["language"]["include"])
        self.assertEqual("水鳥", value["state"]["topic"])

    def test_names_alone_are_no_edit_if_the_planner_fails(self):
        broken = {"error": "planner_incomplete"}
        value, _ = self.planned_turn(
            "英文還是中文", broken, broken, state=TAINAN
        )
        self.assertEqual("unavailable", value["status"])
        self.assertEqual("水鳥", value["state"]["topic"])

    def test_names_that_are_the_whole_wish_keep_the_subject(self):
        query = "英文還是中文"
        roles = {"英文": "include", "中文": "include"}
        for topic in (None, query):
            plan = {"kind": "new_search", "topic": topic, "roles": roles}
            value, _ = self.planned_turn(query, plan, state=TAINAN)
            state = value["state"]
            self.assertEqual(["eng", "zho"], state["language"]["include"])
            self.assertEqual("水鳥", state["topic"])

    def test_a_name_to_keep_stays_a_filter(self):
        chinese = {"mode": "any", "include": ["zho"], "exclude": []}
        value, _ = self.planned_turn(
            "保留中文，改找降雨",
            {"kind": "new_search", "topic": "降雨"},
            state={**TAINAN, "language": chinese},
        )
        self.assertEqual(chinese, value["state"]["language"])
        self.assertEqual("降雨", value["state"]["topic"])

    def test_a_count_becomes_a_search_for_the_name(self):
        roles = {"2020年": "include", "英文": "topic"}
        value, asked = self.planned_turn(
            "2020年有幾個英文教師",
            {"kind": "count", "topic": "英文教師", "roles": roles},
            {"kind": "new_search", "topic": "英文", "roles": roles},
            state={},
            shown=(),
        )
        self.assertEqual(2, len(asked))
        self.assertEqual("英文", value["state"]["topic"])
        self.assertEqual("2020", value["state"]["time"]["start"])

    def test_an_earlier_search_comes_back_without_a_notice(self):
        value, _ = self.planned_turn(
            "回到中文教學",
            {"kind": "refine", "back_to": 1, "roles": {"中文": "topic"}},
            earlier_searches=[{"topic": "中文教學"}],
        )
        self.assertEqual("中文教學", value["state"]["topic"])
        self.assertEqual([], value["notices"])


class TitleAsSubjectTests(PlanningCase):
    """An organization can be called like a subject of other ones."""

    def searched(
        self, query, *, keywords=("water quality",), first=True, **plan
    ):
        rows = {
            title: {"publisher": (title,), "title": "", "keywords": keywords}
            for title in ("Water Quality", "Bay Lab", "Reef Lab", "Dune Lab")
        }
        documents = [
            {"dataset_id": key, "organization_id": key} for key in rows
        ]
        self.engine.search.facets.bundle = CatalogBundle(
            "a", "b", tuple(documents), {}, rows
        )
        plan = {"kind": "new_search", **plan}
        return self.scripted_turn(query, plan, first_search=first).state

    def planned(self, query, **options):
        state = self.searched(query, **options)
        return state.topic, state.publisher and state.publisher.include

    def test_the_last_subject_of_a_message_is_no_filter(self):
        name = {"Water Quality": "include"}
        expected = "Water Quality", None
        for query, roles in (
            ("Water Quality", name),
            ("Water Quality datasets", name),
            ("Water Quality 2020", {**name, "2020": "include"}),
        ):
            for topic in (None, query):
                with self.subTest(query, topic=topic):
                    given = self.planned(query, topic=topic, roles=roles)
                    self.assertEqual(expected, given)
        # The year stays a filter.
        roles = {**name, "2020": "include"}
        state = self.searched("Water Quality 2020", topic=None, roles=roles)
        self.assertEqual("2020", state.time.start)
        # The planner takes it for a new subject, too.
        query = "Water Quality"
        given = self.planned(query, topic=query, roles=name, first=False)
        self.assertEqual(expected, given)

    def test_beside_another_subject_it_can_be_a_filter(self):
        name = {"Water Quality": "include"}
        given = self.planned(
            "tides by Water Quality", topic="tides", roles=name
        )
        self.assertEqual(("tides", ["Water Quality"]), given)
        for kind in ("refine", "new_search"):
            given = self.planned(
                "Water Quality", kind=kind, roles=name, first=False
            )
            self.assertEqual((WATERBIRDS["topic"], ["Water Quality"]), given)

        name["1984"] = "topic"
        for query in ("1984 by Water Quality", "1984 Water Quality"):
            given = self.planned(query, topic="1984", roles=name)
            self.assertEqual(("1984", ["Water Quality"]), given)

    def test_a_clear_wish_for_the_publisher_stays_a_filter(self):
        expected = "", ["Water Quality"]
        query = "published by Water Quality"
        given = self.planned(query, roles={query: "include"})
        self.assertEqual(expected, given)
        name = {"Water Quality": "include"}
        for query in ("By Water Quality", "Only datasets from Water Quality"):
            with self.subTest(query):
                self.assertEqual(expected, self.planned(query, roles=name))
        # A list without a subject is in force.
        shown = {"browse": True, "publisher": {"include": ["Bay Lab"]}}
        with patch.object(fixtures, "WATERBIRDS", shown):
            for query in (
                "Water Quality",
                "Change publisher to Water Quality",
            ):
                name = {"Water Quality": "only"}
                given = self.planned(query, roles=name, first=False)
                self.assertEqual(expected, given)
        # Nobody else writes about it.
        query = "Water Quality"
        given = self.planned(query, keywords=(), roles={query: "include"})
        self.assertEqual(expected, given)

    def test_a_refused_title_is_no_subject(self):
        for query in (
            "Water Quality, no, not Water Quality",
            "Water Quality, except Water Quality",
        ):
            with self.subTest(query):
                self.assertEqual(("", None), self.planned(query, roles={}))
