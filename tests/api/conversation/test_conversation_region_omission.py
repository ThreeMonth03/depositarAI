"""Name an unsupported region once, through planner and literal paths."""

from unittest.mock import patch

import pytest

from search.api.retrieval.engine import RetrievalEngine
from tests.support.conversation_http import CLOCK, ConversationHTTPCase
from tests.support.dataset_fixtures import KEY

pytestmark = pytest.mark.image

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
# Lists with an unsupported direction: the applied area, the topic and the
# omitted labels. The other members never filter. They apply as a
# preference when one exists, or join the topic.
LISTS = (
    (
        "臺灣東北部和西南部",
        None,
        "蛾類紀錄",
        ["region 東北部", "region 西南部"],
    ),
    ("東北部、中部", None, "中部 蛾類紀錄", ["area_list 東北部、中部"]),
    ("東部和中南部", None, "東部 蛾類紀錄", ["area_list 東部、中南部"]),
    ("北部和東北部", None, "北部 蛾類紀錄", ["area_list 北部、東北部"]),
    ("臺北市和東北部", f"prefer:{TAIPEI}", "蛾類紀錄", ["region 東北部"]),
    (
        "北部、中部和西南部",
        None,
        "北部 中部 蛾類紀錄",
        ["area_list 北部、中部、西南部"],
    ),
)


def _place_omissions(reply):
    return [
        notice
        for notice in reply["notice_details"]["notices"]
        if notice["code"] == "conditions_omitted"
        and any(
            label["value"] == "area_filter"
            or label["value"].startswith("region ")
            for label in notice["params"]["labels"]
        )
    ]


class RegionOmissionTests(ConversationHTTPCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )

    def turn(self, query, topic, written):
        fields = {"topic": topic}
        if written:
            fields["decisions"] = {
                "place": {
                    "operation": "set",
                    "source": "turn",
                    "text": written,
                    "reference": "named",
                    "role": "area",
                }
            }
        self.use_model_output(**fields)
        reply = self.send(query=query).json()
        self.assertEqual("ok", reply["status"], reply)
        return reply

    def test_one_notice_names_the_written_region(self):
        for template, topic, written, region in REGIONS:
            for decided in (written, None):
                with self.subTest(written=written, decided=decided):
                    reply = self.turn(template.format(written), topic, decided)
                    self.assertIsNone(reply["state"].get("place"))
                    (notice,) = _place_omissions(reply)
                    self.assertEqual(
                        [{"kind": "category", "value": f"region {region}"}],
                        notice["params"]["labels"],
                    )
                    self.assertRegex(
                        notice["text"], f"：(?:{region}|{written})。"
                    )

    def test_direction_lists_apply_or_name_every_member(self):
        for written, place, topic, labels in LISTS:
            for decided in (written, None):
                with self.subTest(written=written, decided=decided):
                    query = f"找{written}的蛾類紀錄"
                    reply = self.turn(query, "蛾類紀錄", decided)
                    self.assertEqual(place, reply["state"].get("place"))
                    self.assertEqual(topic, reply["state"]["topic"])
                    self.assertEqual(topic, reply["retrieval_text"]["query"])
                    notices = reply["notice_details"]["notices"]
                    self.assertEqual(
                        labels,
                        [
                            label["value"]
                            for notice in notices
                            if notice["code"] == "conditions_omitted"
                            for label in notice["params"]["labels"]
                        ],
                    )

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
        self.assertEqual([], _place_omissions(reply))
