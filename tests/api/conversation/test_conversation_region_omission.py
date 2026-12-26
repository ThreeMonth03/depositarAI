"""Name an unsupported region once, and search for its name."""

from unittest.mock import patch

from depositarai.api.retrieval.facets import FacetLabels
from tests.support.conversation_http import CLOCK, ConversationHTTPCase
from tests.support.dataset_fixtures import KEY, PLAN, searched_as_text

# Directions outside the catalog regions: a query with the written name,
# the subject, the written name and the reported name.
REGIONS = (
    ("找蛾類紀錄，地區是{}", "蛾類紀錄", "臺灣西部", "西部"),
    ("找{}的蛾類紀錄", "蛾類紀錄", "台灣西部", "西部"),
    ("找蛾類紀錄，地區是{}", "蛾類紀錄", "臺灣東北部", "東北部"),
    ("找{}的蛾类纪录", "蛾类纪录", "台湾西南部", "西南部"),
    ("找{}的蛾類紀錄", "蛾類紀錄", "臺灣中南部", "中南部"),
    ("Find moths in {}", "moths", "western Taiwan", "西部"),
    ("Find moths in {}", "moths", "north-eastern Taiwan", "東北部"),
    ("Find moths in {}", "moths", "southwestern Taiwan", "西南部"),
)
TAIPEI = "63000"
# No filter holds two areas, so every member gets a notice and joins the topic.
LISTS = (
    ("臺灣東北部和西南部", ["臺灣東北部", "西南部"]),
    ("東北部、中部", ["東北部", "中部"]),
    ("東部和中南部", ["東部", "中南部"]),
    ("北部和東北部", ["北部", "東北部"]),
    ("臺北市和東北部", ["臺北市", "東北部"]),
    ("北部、中部和西南部", ["北部", "中部", "西南部"]),
)


class RegionOmissionTests(ConversationHTTPCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(FacetLabels, "supports_place", True))

    def turn(self, query: str, topic: str, names: list[str]):
        self.backend.plan = {
            **PLAN,
            "topic": topic,
            "roles": dict.fromkeys(names, "include"),
        }
        reply = self.send(query=query).json()
        self.assertEqual("ok", reply["status"], reply)
        self.assertIsNone(reply["state"].get("place"))
        return reply

    def test_one_notice_names_the_written_region(self):
        for template, topic, written, region in REGIONS:
            with self.subTest(written=written):
                reply = self.turn(template.format(written), topic, [written])
                (notice,) = reply["notice_details"]["notices"]
                self.assertEqual(
                    [{"kind": "category", "value": f"region {region}"}],
                    notice["params"]["labels"],
                )
                self.assertEqual(searched_as_text(written), notice["text"])

    def test_direction_lists_name_every_member(self):
        for written, names in LISTS:
            with self.subTest(written=written):
                reply = self.turn(f"找{written}的蛾類紀錄", "蛾類紀錄", names)
                self.assertEqual(
                    " ".join([*names, "蛾類紀錄"]), reply["state"]["topic"]
                )
                self.assertEqual([searched_as_text(*names)], reply["notices"])

    def test_format_edit_keeps_a_listed_preference(self):
        # The topic of a format edit is no new area list.
        state = {
            "topic": "臺北市和東北部的蛾類紀錄",
            "place": f"prefer:{TAIPEI}",
        }
        csv = {"group": "formats_include", "mode": "any", "values": ["CSV"]}
        reply = self.client.post(
            "/v1/turn",
            headers={"Authorization": "Bearer " + KEY},
            json={
                "context": CLOCK,
                "state": state,
                "edit": {"op": "add", "value": csv},
            },
        ).json()
        self.assertEqual("ok", reply["status"], reply)
        self.assertEqual(f"prefer:{TAIPEI}", reply["state"]["place"])
        self.assertEqual([], reply["notices"])
