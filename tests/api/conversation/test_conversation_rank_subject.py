"""Build the bilingual text used for retrieval and reranking."""

from unittest.mock import patch

from depositarai.api.retrieval.facets import FacetLabels
from tests.support.conversation_http import CLOCK, ConversationHTTPCase
from tests.support.dataset_fixtures import KEY

TAIPEI_CODE = "63000"
TAIPEI = f"prefer:{TAIPEI_CODE}"
NORTH = "region:北部"
KAOHSIUNG_CODE = "64000"
KAOHSIUNG = f"prefer:{KAOHSIUNG_CODE}"
KAOHSIUNG_FILTER = f"county:{KAOHSIUNG_CODE}"


class RankReplayTests(ConversationHTTPCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(FacetLabels, "supports_place", True))

    def test_a_new_place_replaces_the_name_in_the_subject(self):
        for topic, followup, subject, chinese, english in (
            (
                "Taipei City river water quality monitoring",
                "Switch to Kaohsiung City instead",
                "river water quality monitoring",
                "河川水質監測",
                [],
            ),
            ("台北市公廁", "改成高雄市", "公廁", None, ["public toilets"]),
        ):
            with self.subTest(followup=followup):
                self.backend.plan = {
                    "kind": "refine",
                    "topic": None,
                    "roles": {"1": "include"},
                }
                self.backend.translation = {"topic_zh": chinese}
                self.backend.english = {"topic_en": english}
                reply = self.send(
                    query=followup, state={"topic": topic, "place": TAIPEI}
                ).json()
                self.assertEqual("ok", reply["status"], reply)
                self.assertEqual(KAOHSIUNG, reply["state"].get("place"))
                self.assertEqual(
                    {
                        "query": subject,
                        "query_zh": chinese,
                        "query_en": english,
                    },
                    reply["retrieval_text"],
                )

    def test_the_reply_says_which_text_ranked_the_datasets(self):
        for query, state, ranked in (
            ("高雄的呢", {}, "高雄 舊航圖"),
            ("改成 CSV", {"place": KAOHSIUNG}, "高雄 舊航圖"),
            # A filter checks this area for each dataset.
            ("改成 CSV", {"place": KAOHSIUNG_FILTER}, None),
            ("改成 CSV", {}, None),
        ):
            with self.subTest(query=query, state=state):
                self.backend.plan = {
                    "kind": "refine",
                    "topic": None,
                    "roles": {"1": "include"},
                }
                self.backend.calls.clear()
                state = {"topic": "舊航圖", **state}
                reply = self.send(query=query, state=state).json()
                self.assertEqual("舊航圖", reply["state"]["topic"], reply)
                self.assertEqual("舊航圖", reply["retrieval_text"]["query"])
                self.assertEqual(ranked, reply.get("ranking_query"))
                [searched] = [
                    payload["query"]
                    for operation, payload, _ in self.backend.calls
                    if operation == "retrieve"
                ]
                self.assertEqual(ranked or "舊航圖", searched)

    def test_an_edited_area_leaves_the_subject_and_its_translations(self):
        topic = "kite launch counts in Northern Taiwan"
        saved = {
            # The words of the message can name the old area, too.
            "query": topic + " from the festival up north",
            "query_zh": "北臺灣的紙鳶放飛次數",
            "query_en": ["Northern Taiwan kite launches"],
        }
        cleaned = {
            "query": "kite launch counts",
            "query_zh": "紙鳶放飛次數",
            "query_en": ["kite launches"],
        }
        moved = {"group": "place", "area": KAOHSIUNG_FILTER}
        short = cleaned["query"]
        for edit, area, subject, expected in (
            (
                {"op": "update", "value": moved},
                KAOHSIUNG_FILTER,
                short,
                cleaned,
            ),
            ({"op": "remove", "group": "place"}, None, short, cleaned),
            ({"op": "repeat"}, NORTH, topic, saved),
        ):
            with self.subTest(edit=edit):
                reply = self.client.post(
                    "/v1/turn",
                    headers={"Authorization": "Bearer " + KEY},
                    json={
                        "context": CLOCK,
                        "edit": edit,
                        "state": {"topic": topic, "place": NORTH},
                        "retrieval_text": saved,
                    },
                )
                self.assertEqual(200, reply.status_code, reply.text)
                result = reply.json()
                self.assertEqual(area, result["state"].get("place"))
                self.assertEqual(subject, result["state"]["topic"])
                self.assertEqual(expected, result["retrieval_text"])
