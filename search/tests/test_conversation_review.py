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
        if previous:
            response = self.send(query=query, state=previous)
        else:
            response = self.send(query=query)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual("ok", response.json()["status"], response.text)
        return response.json()

    def test_f1_typed_area_can_change_and_clear(self):
        for query, change, clear in (
            ("列出台北市的資料集", "只看高雄市", "不限地區"),
            ("列出台北市的数据集", "改成高雄市", "不限地区"),
            (
                "List datasets in Taipei City",
                "Only Kaohsiung City",
                "Any region",
            ),
            (
                "List datasets in Taipei City",
                "Switch to Kaohsiung City instead",
                "Clear the area filter",
            ),
        ):
            with self.subTest(change=change, clear=clear):
                state = self.planned(
                    query, action="clarify", reason="missing_topic"
                )["state"]
                self.assertEqual("county:63000", state["place"])
                changed = self.planned(change, previous=state)["state"]
                self.assertTrue(changed["browse"])
                self.assertEqual("county:64000", changed["place"])
                cleared = self.planned(clear, previous=changed)["state"]
                self.assertTrue(cleared["browse"])
                self.assertIsNone(cleared.get("place"))

    def test_f1_map_selection_keeps_precedence(self):
        for query, change in (
            ("找空氣品質資料", "只看高雄市"),
            ("找空气质量数据", "只看高雄市"),
            ("Find air quality data", "Only Kaohsiung City"),
        ):
            with self.subTest(query=query):
                self.use_model_output(topic="air quality")
                reply = self.send(query=query, map_area="county:63000")
                state = reply.json()["state"]
                self.assertEqual("county:63000", state["place"])
                changed = self.planned(change, previous=state)["state"]
                self.assertEqual("county:63000", changed["place"])

    def test_f2_initial_area_browse_falls_back_with_notice(self):
        for query, label in (
            ("列出台北市的資料集", "臺北市"),
            ("列出台北市的数据集", "臺北市"),
            ("List datasets in southern Taiwan", "南部"),
        ):
            for metadata in (False, True):
                with self.subTest(query=query, metadata=metadata):
                    with (
                        patch.object(
                            RetrievalEngine, "supports_place", metadata
                        ),
                        patch(
                            "search.api.conversation.periods.area_members",
                            side_effect=OSError(
                                "fixture membership unavailable"
                            ),
                        ),
                    ):
                        result = self.planned(
                            query, action="clarify", reason="missing_topic"
                        )
                    self.assertEqual(query, result["state"]["topic"])
                    self.assertIsNone(result["state"].get("place"))
                    self.assertIn(label, " ".join(result["notices"]))

    def test_f3_referential_switch_keeps_topic_and_conditions(self):
        for query, name, planned, time in (
            ("Instead find newer ones", "air quality", None, None),
            (
                "Instead find the ones from 2015",
                "air quality",
                None,
                {"start": "2015", "end": "2015"},
            ),
            (
                "Instead find only the hourly ones",
                "air quality",
                "hourly air quality",
                None,
            ),
            ("Instead find English datasets", "air quality", None, None),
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
        for query, topic in (
            ("改找高雄市", "高雄市"),
            ("改找高雄的数据", "高雄"),
            ("Switch to Kaohsiung City", "Kaohsiung City"),
            ("Instead find Kaohsiung City", "Kaohsiung City"),
        ):
            with self.subTest(query=query):
                state = self.planned(
                    query, previous=BROWSE, topic=topic, action="new_search"
                )["state"]
                self.assertTrue(state["browse"])
                self.assertEqual("county:64000", state["place"])
                for key in ("time", "formats"):
                    self.assertEqual(BROWSE[key], state[key])

    def test_f5_switch_applies_written_area(self):
        for query, topic in (
            ("改找高雄市的紙鳶放飛次數", "紙鳶放飛次數"),
            ("改找高雄市的纸鸢放飞次数", "纸鸢放飞次数"),
            (
                "Instead find kite launch counts in Kaohsiung City",
                "kite launch counts",
            ),
        ):
            with self.subTest(query=query):
                state = self.planned(
                    query, previous=BROWSE, topic=topic, action="new_search"
                )["state"]
                self.assertEqual(topic, state["topic"])
                self.assertEqual("prefer:64000", state["place"])
                self.assertIsNone(state["formats"])
                self.assertIsNone(state["time"])

    def test_f5_switch_honors_retention_wording(self):
        for query, topic, groups in (
            ("改找紙鳶放飛次數 條件不變", "紙鳶放飛次數", FILTERS),
            ("改找纸鸢放飞次数 条件不变", "纸鸢放飞次数", FILTERS),
            (
                "Instead find kite launch counts, keep the same filters",
                "kite launch counts",
                FILTERS,
            ),
            (
                "Instead find kite launch counts with the same conditions",
                "kite launch counts",
                FILTERS,
            ),
            (
                "Instead find kite launch counts in the same area",
                "kite launch counts",
                ("place",),
            ),
        ):
            with self.subTest(query=query):
                state = self.planned(
                    query, previous=BROWSE, topic=topic, action="new_search"
                )["state"]
                self.assertEqual(topic, state["topic"])
                for key in FILTERS:
                    self.assertEqual(
                        BROWSE[key] if key in groups else None, state.get(key)
                    )

    def test_f8_switch_phrasing_replaces_browse_subject(self):
        for query, topic in (
            ("Find kite launch counts instead", "kite launch counts"),
            ("Search for kite launch counts instead", "kite launch counts"),
            ("Instead search for kite launch counts", "kite launch counts"),
            ("Instead, look for kite launch counts", "kite launch counts"),
            ("Instead show me kite launch counts", "kite launch counts"),
            ("請改找紙鳶放飛次數", "紙鳶放飛次數"),
            ("那改找紙鳶放飛次數", "紙鳶放飛次數"),
            ("改搜纸鸢放飞次数", "纸鸢放飞次数"),
        ):
            with self.subTest(query=query):
                state = self.planned(
                    query, previous=BROWSE, topic=topic, action="new_search"
                )["state"]
                self.assertEqual(SearchState(topic=topic).model_dump(), state)

    def test_f6_place_and_numeric_subject_remain_a_search(self):
        for query, topic in (
            ("找台北101的資料", "台北101"),
            ("找台北101的数据", "台北101"),
            ("Find Taipei 101 datasets", "Taipei 101"),
        ):
            with self.subTest(query=query):
                state = self.planned(query, topic=topic, action="new_search")[
                    "state"
                ]
                self.assertIn("101", state["topic"])
                self.assertFalse(state.get("browse"))

    def test_f7_unresolved_distance_keeps_place_in_search_topic(self):
        for query, place in (
            ("列出台北附近的資料集", "台北"),
            ("列出台北附近的数据集", "台北"),
            ("List datasets near Taipei City within 10 km", "Taipei"),
        ):
            with self.subTest(query=query):
                result = self.planned(
                    query, action="clarify", reason="missing_topic"
                )
                state = result["state"]
                self.assertFalse(state.get("browse"))
                self.assertIn(place, state["topic"])
                self.assertIsNone(state.get("place"))
                self.assertIn("distance_filter", str(result["notice_details"]))
