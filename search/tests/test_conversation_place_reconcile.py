"""Account for each geographic word through the search turn API."""

from unittest.mock import patch

from search.api.retrieval.engine import RetrievalEngine
from search.tests.conversation_test_support import ConversationHTTPCase

NAMES = (
    ("苗栗17號豌豆的種子重量", "苗栗"),
    ("宜蘭號渡輪的引擎保養資料", "宜蘭"),
    ("Logbooks for the Keelung Ember vessel", "Keelung"),
    ("Seed tests for Changhua No. 31 bean line", "Changhua"),
    ("Genetic survey of the Hsinchu Mistwing species", "Hsinchu"),
    ("Minutes from Nantou Lantern Association", "Nantou"),
    ("找南投霧鈴公司的登記資料", "南投"),
    ("Battery specs for the Taoyuan Firefly product", "Taoyuan"),
)


class PlaceReconcileTests(ConversationHTTPCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )

    def search_turn(self, query, previous=None, **plan):
        turn = {}
        if previous:
            turn["state"] = previous["state"]
            turn["previous_search"] = previous["retrieval_text"]
        model = {
            "action": "new_search",
            "time": "keep",
            "formats": "keep",
            "extensions": "keep",
            "reason": "none",
            **plan,
        }
        reply, _ = self.turn_with_model(model, query=query, **turn)
        self.assertEqual("ok", reply["status"], reply["message"])
        self.assertIsNotNone(reply["search"], reply)
        return reply

    def assert_place_outcome(self, reply, name, *, area=None, guarded=False):
        committed = reply["state"].get("place")
        omissions = [
            notice
            for notice in reply.get("notice_details", {}).get("notices", [])
            if notice["code"] == "conditions_omitted"
            and name.casefold() in notice["text"].casefold()
        ]
        applied = area is not None and committed == area
        self.assertEqual(
            1, applied + len(omissions) + guarded, (committed, omissions)
        )
        self.assertEqual(area, committed, reply["notices"])
        if guarded:
            self.assertNotIn(
                name.casefold(), " ".join(reply["notices"]).casefold()
            )

    def test_name_only_turns_have_no_area_or_notice(self):
        for topic, name in NAMES:
            with self.subTest(topic=topic):
                reply = self.search_turn(topic, topic=topic)
                self.assert_place_outcome(reply, name, guarded=True)
