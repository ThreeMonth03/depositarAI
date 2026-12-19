"""Replay conversation refinements and replacements through the API."""

from unittest.mock import patch

from search.api.conversation.wire_types import SearchState
from search.api.retrieval.engine import RetrievalEngine
from search.tests.conversation_test_support import ConversationHTTPCase
from search.tests.fixtures import IDS

FILTERS = {
    "place": "region:北部",
    "time": {"start": "2010", "end": "2012"},
    "formats": {"include": ["CSV"]},
}
BROWSE = SearchState(browse=True, **FILTERS).model_dump()
TAIPEI = "List datasets in Taipei City"
KITES = "kite launch counts"
YEAR = {"start": "2015", "end": "2015"}


class ConversationReviewTests(ConversationHTTPCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )
        self.enterContext(
            patch(
                "search.api.conversation.periods.area_members",
                return_value={IDS[0]},
            )
        )

    def planned(
        self, query, *, previous=None, action="refine", topic=None, **fields
    ):
        self.use_model_output(action=action, topic=topic, **fields)
        extras = {"state": previous} if previous else {}
        response = self.send(query=query, **extras)
        self.assertEqual(200, response.status_code, response.text)
        return response.json()

    def browse(self, query):
        return self.planned(query, action="clarify", reason="missing_topic")

    def new_search(self, query, topic, previous=None):
        reply = self.planned(
            query, previous=previous, topic=topic, action="new_search"
        )
        return reply["state"]

    def test_f1_typed_area_can_change_and_clear(self):
        for query, change, clear in (
            ("列出台北市的資料集", "只看高雄市", "不限地區"),
            ("列出台北市的数据集", "改成高雄市", "不限地区"),
            (TAIPEI, "Only Kaohsiung City", "Any region"),
            (
                TAIPEI,
                "Switch to Kaohsiung City instead",
                "Clear the area filter",
            ),
        ):
            state = self.browse(query)["state"]
            with self.subTest(change=change):
                self.assertEqual(f"county:{63000}", state["place"])
                changed = self.planned(change, previous=state)["state"]
                self.assertTrue(changed["browse"])
                self.assertEqual(f"county:{64000}", changed["place"])
            with self.subTest(clear=clear):
                cleared = self.planned(clear, previous=state)["state"]
                self.assertTrue(cleared["browse"])
                self.assertIsNone(cleared.get("place"))

    def test_f1_map_selection_keeps_precedence(self):
        self.use_model_output(topic="air quality")
        state = self.send(
            query="Find air quality data", map_area=f"county:{63000}"
        ).json()["state"]
        for query in ("只看高雄市", "Only Kaohsiung City"):
            changed = self.planned(query, previous=state)["state"]
            self.assertEqual(f"county:{63000}", changed["place"])

    def test_f2_initial_area_browse_falls_back_with_notice(self):
        for query, label in (
            ("列出台北市的資料集", "臺北市"),
            ("列出台北市的数据集", "臺北市"),
            ("List datasets in southern Taiwan", "南部"),
        ):
            for metadata in (False, True):
                with (
                    self.subTest(query=query, metadata=metadata),
                    patch.object(RetrievalEngine, "supports_place", metadata),
                    patch(
                        "search.api.conversation.periods.area_members",
                        side_effect=OSError,
                    ),
                ):
                    result = self.browse(query)
                    self.assertEqual(query, result["state"]["topic"])
                    self.assertIsNone(result["state"].get("place"))
                    self.assertIn(label, " ".join(result["notices"]))

    def test_f3_referential_switch_keeps_topic_and_conditions(self):
        air, hourly = "air quality", "hourly air quality"
        for query, name, planned, time in (
            ("Instead find newer ones", air, None, None),
            ("Instead find the ones from 2015", air, None, YEAR),
            ("Instead find only the hourly ones", air, hourly, None),
            ("Instead find English datasets", air, None, None),
            ("改找新一點的", "空氣品質", None, None),
            ("改找英文版的", "空气质量", None, None),
        ):
            with self.subTest(query=query):
                previous = SearchState(topic=name, **FILTERS).model_dump()
                state = self.planned(
                    query,
                    previous=previous,
                    topic=planned,
                    time=time or "keep",
                )["state"]
                self.assertIn(name, state["topic"])
                self.assertEqual(previous["place"], state["place"])
                self.assertEqual(previous["formats"], state["formats"])
                self.assertEqual(time or previous["time"], state["time"])

    def test_f4_place_only_switch_keeps_browse_filters(self):
        prior = self.browse(
            "List CSV datasets in Taipei City from 2010 to 2012"
        )["state"]
        prior.pop("place_source", None)
        for query, topic in (
            ("改找高雄市", "高雄市"),
            ("改找高雄的数据", "高雄"),
            ("Switch to Kaohsiung City", "Kaohsiung City"),
            ("Instead find Kaohsiung City", "Kaohsiung City"),
        ):
            with self.subTest(query=query):
                state = self.new_search(query, topic, prior)
                self.assertTrue(state["browse"])
                self.assertEqual(f"county:{64000}", state["place"])
                for key in ("time", "formats"):
                    self.assertEqual(prior[key], state[key])

    def test_f5_switch_applies_written_area(self):
        for query, topic in (
            ("改找高雄市的紙鳶放飛次數", "紙鳶放飛次數"),
            ("改找高雄市的纸鸢放飞次数", "纸鸢放飞次数"),
            (
                "Instead find kite launch counts in Kaohsiung City",
                KITES,
            ),
        ):
            with self.subTest(query=query):
                state = self.new_search(query, topic, BROWSE)
                self.assertEqual(topic, state["topic"])
                self.assertEqual(f"prefer:{64000}", state["place"])
                self.assertIsNone(state["formats"])
                self.assertIsNone(state["time"])

    def test_f5_switch_honors_retention_wording(self):
        for prefix, topic, suffix, groups in (
            ("改找", "紙鳶放飛次數", " 條件不變", FILTERS),
            ("改找", "纸鸢放飞次数", " 条件不变", FILTERS),
            ("Instead find ", KITES, ", keep the same filters", FILTERS),
            ("Instead find ", KITES, " with the same conditions", FILTERS),
            ("Instead find ", KITES, " in the same area", ("place",)),
        ):
            query = prefix + topic + suffix
            with self.subTest(query=query):
                state = self.new_search(query, topic, BROWSE)
                self.assertEqual(topic, state["topic"])
                self.assertEqual(
                    {
                        key: BROWSE[key] if key in groups else None
                        for key in FILTERS
                    },
                    {key: state.get(key) for key in FILTERS},
                )

    def test_f8_switch_phrasing_replaces_browse_subject(self):
        for query, topic in (
            ("Find kite launch counts instead", KITES),
            ("Search for kite launch counts instead", KITES),
            ("Instead search for kite launch counts", KITES),
            ("Instead, look for kite launch counts", KITES),
            ("Instead show me kite launch counts", KITES),
            ("請改找紙鳶放飛次數", "紙鳶放飛次數"),
            ("那改找紙鳶放飛次數", "紙鳶放飛次數"),
            ("改搜纸鸢放飞次数", "纸鸢放飞次数"),
        ):
            with self.subTest(query=query):
                state = self.new_search(query, topic, BROWSE)
                self.assertEqual(SearchState(topic=topic).model_dump(), state)

    def test_f6_place_and_numeric_subject_remain_a_search(self):
        for query, topic in (
            ("找台北101的資料", "台北101"),
            ("找台北101的数据", "台北101"),
            ("Find Taipei 101 datasets", "Taipei 101"),
        ):
            with self.subTest(query=query):
                state = self.new_search(query, topic)
                self.assertIn("101", state["topic"])
                self.assertFalse(state.get("browse"))

    def test_f7_unresolved_distance_keeps_place_in_search_topic(self):
        for query, place in (
            ("列出台北附近的資料集", "台北"),
            ("列出台北附近的数据集", "台北"),
            ("List datasets near Taipei City within 10 km", "Taipei"),
        ):
            with self.subTest(query=query):
                result = self.browse(query)
                state = result["state"]
                self.assertFalse(state.get("browse"))
                self.assertIn(place, state["topic"])
                self.assertIsNone(state.get("place"))
                self.assertIn("distance_filter", str(result["notice_details"]))

    def test_f9_area_replacement_in_both_scripts_and_english(self):
        for query, topic, change in (
            ("找台北市的河川水質監測資料", "河川水質監測", "換成高雄市"),
            ("找台北市的河川水质监测数据", "河川水质监测", "换成高雄市"),
            (
                "Find Taipei City river monitoring",
                "Taipei City river monitoring",
                "Change to Kaohsiung City",
            ),
        ):
            with self.subTest(change=change):
                state = self.new_search(query, topic)
                self.assertEqual(f"prefer:{63000}", state.get("place"))
                result = self.planned(change, previous=state)
                self.assertEqual(
                    f"prefer:{64000}", result["state"].get("place")
                )
                self.assertIn(
                    topic.removeprefix("Taipei City "),
                    result["retrieval_text"]["query"],
                )

    def test_f10_from_last_year_is_a_whole_year(self):
        for query, place, csv in (
            ("列出台北市從去年的資料集", f"county:{63000}", False),
            ("列出台北市从去年的数据集", f"county:{63000}", False),
            ("List datasets from last year", None, False),
            ("List CSV datasets from last year", None, True),
            (f"{TAIPEI} from last year", f"county:{63000}", False),
        ):
            with self.subTest(query=query):
                state = self.browse(query)["state"]
                self.assertTrue(state.get("browse"))
                self.assertEqual(
                    {"start": "2025-01-01", "end": "2025-12-31"}, state["time"]
                )
                self.assertEqual(place, state.get("place"))
                self.assertEqual(csv, bool(state["formats"]))
