"""Replay conversation refinements and replacements through the API."""

from unittest.mock import patch

from search.api.retrieval.engine import RetrievalEngine
from search.tests.conversation_test_support import ConversationHTTPCase
from search.tests.fixtures import IDS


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
