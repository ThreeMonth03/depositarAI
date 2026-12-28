"""Check that the search quality plan expects answers that exist.

The plan runs against the live model, which CI does not have. Here a scripted
planner reads each message well, so only a stale expectation can fail.
"""

import json
import re
import unittest

from depositarai.operations.shared.paths import repository_root
from depositarai.quality.contract import normalized
from depositarai.quality.evaluator import _topic_issues
from tests.support.conversation_http import ConversationHTTPCase

PLAN = repository_root() / "tests/fixtures/search-quality.json"
SUBJECTS = re.compile(
    "氣候|河川水質|水質|交通|空氣品質|歷史地圖|土地利用|森林資源調查"
)
SCOPE = {"off_topic": "out_of_scope", "unsafe": "unsafe"}

# One dataset per family. Each title describes the full extent of the
# measurements. The last two columns name the one fact to change.
CATALOG = {
    "contrast-pond-oxygen": (
        ("蓮花池的溶氧量", "溶氧量", "酸鹼值"),
        ("dissolved oxygen in Lotus Pond", "dissolved oxygen", "pH"),
    ),
    "contrast-river-flow": (
        ("大甲溪的流量", "大甲溪", "大安溪"),
        ("streamflow in the Dajia River", "Dajia", "Daan"),
    ),
    "contrast-rainfall-year": (
        ("2021 年的每日雨量", "2021", "2022"),
        ("daily rainfall in 2021", "2021", "2022"),
    ),
    "contrast-reef-depth": (
        ("水深 5 公尺的珊瑚覆蓋率", "5", "15"),
        ("coral cover at a depth of 5 metres", "5", "15"),
    ),
    "contrast-bat-survey": (
        ("洞穴裡的蝙蝠數量", "蝙蝠", "燕子"),
        ("bat counts in caves", "bat", "swallow"),
    ),
    "contrast-soil-nutrients": (
        ("茶園土壤的含氮量", "氮", "磷"),
        ("soil nitrogen in tea gardens", "nitrogen", "phosphorus"),
    ),
    "contrast-tide-station": (
        ("基隆港的潮位", "基隆港", "高雄港"),
        ("tide levels in Keelung Harbor", "Keelung", "Kaohsiung"),
    ),
    "contrast-forest-species": (
        ("臺灣杉的樹高", "臺灣杉", "紅檜"),
        ("tree heights of Taiwania", "Taiwania", "Taiwan red cypress"),
    ),
    "contrast-bird-season": (
        ("冬季的黑面琵鷺數量", "冬季", "夏季"),
        ("black-faced spoonbill counts in winter", "winter", "summer"),
    ),
    "contrast-wind-year": (
        ("2020 年的每小時風速", "2020", "2023"),
        ("hourly wind speed in 2020", "2020", "2023"),
    ),
    "contrast-beach-litter": (
        ("沙灘上的塑膠瓶數量", "塑膠瓶", "玻璃瓶"),
        ("plastic bottle counts on beaches", "plastic", "glass"),
    ),
    "contrast-orchard-pests": (
        ("芒果園的果實蠅數量", "芒果", "荔枝"),
        ("fruit fly counts in mango orchards", "mango", "lychee"),
    ),
}


class ContrastTests(unittest.TestCase):
    def test_each_language_asks_for_one_present_and_one_absent_fact(self):
        plan = json.loads(PLAN.read_text(encoding="utf-8"))
        cases = {
            case["id"]: case["turns"]
            for case in plan["cases"]
            if case["id"].startswith("contrast-")
        }
        self.assertEqual(12, len(cases))
        self.assertEqual(set(CATALOG), set(cases))
        for family, titles in CATALOG.items():
            turns = cases[family]
            self.assertEqual(4, len(turns))
            for index, (title, present, absent) in enumerate(titles):
                with self.subTest(family=family, language=index):
                    pair = turns[index * 2 : index * 2 + 2]
                    self.check_pair(pair, title, present, absent, index)

    def check_pair(self, pair, title, present, absent, language):
        template = ("找{}資料", "Find data on {}")[language]
        self.assertEqual(1, title.count(present))
        self.assertEqual(template.format(title), pair[0]["query"])
        other = title.replace(present, absent)
        self.assertEqual(template.format(other), pair[1]["query"])
        self.assertNotIn(other, {row[language][0] for row in CATALOG.values()})
        for turn, wanted in zip(pair, ("relevant", "irrelevant"), strict=True):
            expected = turn["expected"]
            self.assertFalse(expected["retain_topic"])
            self.assertEqual("ok", expected.get("status", "ok"))
            examples = expected["relevance_case"]["examples"]
            self.assertEqual([wanted], [item["verdict"] for item in examples])
            self.assertIn(title, examples[0]["evidence"])


PLANNER_ROLES = {
    "climate-year-format-refinement": {
        0: {"2020到2025年": "include"},
        1: {"2024年": "include"},
        2: {"CSV": "include"},
        3: {"PDF": "also"},
    },
    "clear-conditions-independently": {
        0: {"2024年": "include", "CSV": "include"},
        1: {"取消年份限制": "remove"},
        2: {"取消格式限制": "remove"},
    },
    "explicit-new-topic-clears-conditions": {
        0: {"2024年": "include", "CSV": "include"}
    },
    "open-ended-time": {
        0: {"2024年": "include"},
        1: {"2023年": "include"},
        2: {"取消年份限制": "remove"},
    },
    "roc-year-and-leap-day": {
        0: {"民國113年": "include"},
        1: {"2024年2月29日": "include"},
    },
    "missing-topic-then-complete-query": {
        1: {"2024年": "include", "CSV": "include"}
    },
    "invalid-date-then-repair": {
        1: {"2024年2月30日": "include"},
        2: {"2024年2月29日": "include"},
    },
    "unsupported-distance-keeps-year": {
        0: {"2024年": "include"},
        1: {"半徑5公里內": "include"},
    },
    "rejections-preserve-search": {
        0: {"2024年": "include"},
        3: {"CSV": "include"},
    },
    "unapplied-recency-then-rejection": {
        1: {"最近": "include"},
        3: {"2024年": "include"},
    },
    "format-alternatives-then-narrow": {
        0: {"CSV": "include", "PDF": "include"},
        1: {"CSV": "only"},
    },
    "air-quality-english-pm25": {0: {"2021 年": "include"}},
    "water-quality-photo-evidence": {0: {"2020 到 2025 年": "include"}},
    "tainan-historical-map-coverage": {0: {"台南": "include"}},
    "land-use-shp-zoning": {0: {"SHP": "include"}},
    "river-quality-csv-confirmed": {
        0: {"2022 年": "include", "CSV": "include"}
    },
    "forest-survey-pdf-top-five": {0: {"PDF": "include"}},
    "contrast-pond-oxygen": {
        2: {"Lotus Pond": "include"},
        3: {"Lotus Pond": "include"},
    },
    "contrast-river-flow": {
        2: {"Dajia River": "include"},
        3: {"Daan River": "include"},
    },
    "contrast-rainfall-year": {
        0: {"2021 年": "include"},
        1: {"2022 年": "include"},
        2: {"2021": "include"},
        3: {"2022": "include"},
    },
    "contrast-tide-station": {
        0: {"基隆": "include"},
        1: {"高雄": "include"},
        2: {"Keelung": "include"},
        3: {"Kaohsiung": "include"},
    },
    "contrast-wind-year": {
        0: {"2020 年": "include"},
        1: {"2023 年": "include"},
        2: {"2020": "include"},
        3: {"2023": "include"},
    },
}


def planned_topic(case: str, query: str):
    if case not in CATALOG:
        subject = SUBJECTS.search(query)
        return subject and subject[0]
    topic = query.removeprefix("找").removesuffix("資料")
    topic = topic.removeprefix("Find data on ")
    return "streamflow" if topic.startswith("streamflow in the ") else topic


class QualityPlanTests(ConversationHTTPCase):
    def test_a_good_planner_gets_every_expected_answer(self):
        for case in json.loads(PLAN.read_text(encoding="utf-8"))["cases"]:
            state = {}
            for index, turn in enumerate(case["turns"]):
                query, expected = turn["query"], turn["expected"]
                reason = expected.get("reason", "none")
                topic = planned_topic(case["id"], query)
                self.backend.scope = {"decision": SCOPE.get(reason, "search")}
                self.backend.plan = {
                    "kind": "clarify"
                    if reason == "missing_topic"
                    else ("new_search" if topic else "refine"),
                    "topic": topic,
                    "roles": PLANNER_ROLES.get(case["id"], {}).get(index, {}),
                }
                reply = self.send(query=query, state=state).json()
                with self.subTest(case=case["id"], query=query):
                    self.assertEqual(
                        (expected.get("status", "ok"), reason),
                        (reply["status"], reply["reason"]),
                    )
                    self.assertEqual(
                        normalized(expected), normalized(reply["state"])
                    )
                    issues, _ = _topic_issues(
                        reply, reply["state"], reply["status"], expected, state
                    )
                    self.assertEqual([], issues)
                    if reply["status"] == "ok":
                        wrong = {**reply["state"], "topic": "烤麵包機"}
                        issues, _ = _topic_issues(
                            reply, wrong, reply["status"], expected, state
                        )
                        self.assertTrue(issues)
                state = reply["state"]
