"""Account for each geographic word through the search turn API."""

from itertools import product
from unittest.mock import patch

import pytest

from search.api.retrieval.engine import RetrievalEngine
from tests.api.conversation.test_conversation_decisions import decision
from tests.support.conversation_http import (
    ConversationHTTPCase,
    slot_replies,
)

pytestmark = pytest.mark.image

NAMES = (
    ("苗栗17號豌豆的種子重量", "苗栗"),
    ("宜蘭號渡輪的引擎保養資料", "宜蘭"),
    ("屏東琥珀號的船艙配置圖", "屏東"),
    ("花蓮紫翅蜻蜓的翼脈圖", "花蓮"),
    ("找南投霧鈴公司的登記資料", "南投"),
    ("花蓮斑翼蛙的族群普查", "花蓮"),
    ("花蓮白帆牌濾網的型錄", "花蓮"),
    ("Logbooks for the Keelung Ember vessel", "Keelung"),
    ("Fuel receipts for the cargo ship Yilan Skylark", "Yilan"),
    ("Seed tests for Changhua No. 31 bean line", "Changhua"),
    ("Genetic survey of the Hsinchu Mistwing species", "Hsinchu"),
    ("Minutes from Nantou Lantern Association", "Nantou"),
    ("genome data for the hualien blue loach", "hualien"),
    ("recall bulletins for the hualien moon rock brand", "hualien"),
    ("Battery specs for the Taoyuan Firefly product", "Taoyuan"),
    ("Manuals for the Kinmen Lantern 6", "Kinmen"),
    ("Field notes for the yilan speckled salamander", "yilan"),
    ("日本據臺時期留下的防潮堤圖", "日本"),
    ("Lighthouse plans from the France colonial era", "France"),
    ("Street lamp plans drawn under Japan’s rule", "Japan"),
    ("德國時代的舊郵驛站位置", "德國"),
    ("日本時期的舊渡口配置圖", "日本"),
    ("Archives of mills from the Japan era", "Japan"),
    ("法國保護國時期的鐵道地圖", "法國"),
)
RECOVERY = (
    ("彰化潮溝水鳥調查", "潮溝水鳥調查", "10007"),
    ("想查夜間在南投山區拍到的蝙蝠", "夜間蝙蝠影像", "10008"),
    ("Salt collectors on the coast of Yunlin", "Salt collectors", "10009"),
    ("Penghu survey of a moth", "Moth inventories", "10016"),
    ("Penghu brass product inventories", "Fitting inventories", "10016"),
)
IDENTIFIERS = (
    ("有在臺東縱谷做的螢火蟲監測 CSV 嗎", "10014", (), "CSV"),
    ("Is there a CSV of gauges in Keelung?", "10017", (), "CSV"),
    ("有在嘉義丘陵架設的風速計讀值嗎", None, ("嘉義",), None),
    ("Are there maps of the Korea coast?", None, ("Korea",), None),
    ("Are there gauge readings in Chiayi?", None, ("Chiayi",), None),
)
OMISSIONS = (
    ("找加拿大林火煙塵飄移的資料", None, ("加拿大",)),
    ("Wave surge heights along the France coast", None, ("France",)),
    ("比較法國與花蓮海岸的潮間帶溫度", "10015", ("法國",)),
    ("Compare France and off Hualien", "10015", ("France",)),
    ("Charts around Taoyuan and off Niue", "68000", ("Niue",)),
    ("釉藥資料不限地區，但也請參考葡萄牙", None, ("葡萄牙",)),
    ("Compare Iceland, Fiji and iceland", None, ("Iceland", "Fiji")),
    ("找冰島沿岸與冰島北部的漂砂紀錄", None, ("冰島",)),
    ("Coral records off China and china", None, ("China",)),
    ("找 China 和 china 外海的潮汐測站", None, ("China",)),
    ("Maps near Osaka", None, ("Osaka",)),
    ("Beach sediment profiles from Cornwall beaches", None, ("Cornwall",)),
    ("日治時期臺南州的漁倉平面圖", None, ("臺南州",)),
    ("清領時期淡水廳的橋樑草圖", None, ("淡水廳",)),
    ("Plans from Tainan Prefecture", None, ("Tainan Prefecture",)),
)


def _decisions(query, mode, operand=None):
    if mode == "none":
        return {}
    quote = query if mode != "stripped" else "absent from the request"
    decisions = {
        kind: decision("clear", quote) for kind in ("time", "format", "place")
    }
    decisions["subject"] = decision("set", quote)
    if operand:
        decisions["place"] = {
            **decision("set", operand),
            "reference": "named",
            "role": "area",
        }
    return {"decisions": decisions}


class PlaceReconcileTests(ConversationHTTPCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )

    def search_turn(self, query, previous=None, **plan):
        turn = {"query": query}
        if previous:
            turn.update(
                state=previous["state"],
                previous_search=previous["retrieval_text"],
            )
        reply, _ = self.turn_with_model(
            {
                "action": "new_search",
                "time": "keep",
                "formats": "keep",
                "extensions": "keep",
                "reason": "none",
                "topic": query,
                **plan,
            },
            **turn,
        )
        self.assertEqual("ok", reply["status"], reply["message"])
        self.assertIsNotNone(reply["search"], reply)
        return reply

    def assert_outcome(
        self, reply, county=None, labels=(), guarded=None, *, role="prefer"
    ):
        area = f"{role}:{county}" if county else None
        notices = (reply.get("notice_details") or {}).get("notices", [])
        self.assertEqual(area, reply["state"].get("place"), reply["notices"])
        omitted = [
            label
            for notice in notices
            if notice["code"] == "conditions_omitted"
            for label in notice["params"]["labels"]
        ]
        self.assertEqual(
            list(labels),
            [
                label["value"]
                for label in omitted
                if label["kind"] == "literal"
            ],
        )
        if area:
            self.assertNotIn(
                "distance_filter", [label["value"] for label in omitted]
            )
        if guarded:
            self.assertNotIn(
                guarded.casefold(), " ".join(reply["notices"]).casefold()
            )

    def test_proper_names_and_eras(self):
        for (query, name), mode in product(NAMES, ("none", "set")):
            with self.subTest(query=query, mode=mode):
                fields = _decisions(query, mode, name)
                reply = self.search_turn(query, **fields)
                self.assert_outcome(reply, guarded=name)

    def test_recovery_with_grounded_and_stripped_decisions(self):
        for (query, topic, area), mode in product(
            RECOVERY, ("stripped", "clear")
        ):
            with self.subTest(query=query, mode=mode):
                reply = self.search_turn(
                    query, topic=topic, **_decisions(query, mode)
                )
                if mode == "stripped":
                    self.assertNotIn("decisions", reply["plan"])
                self.assert_outcome(reply, area)

    def test_explicit_restrictions(self):
        for query, county in (
            ("僅限彰化的豆蛾紀錄", "10007"),
            ("Candlefish only from Yilan", "10002"),
            ("Narrow the buoy records to Kinmen", "09020"),
        ):
            with self.subTest(query=query):
                reply = self.search_turn(
                    query, **_decisions(query, "stripped")
                )
                self.assert_outcome(reply, county, role="county")

    @slot_replies("include_only")
    def test_identifier_fallback(self):
        for query, area, labels, fmt in IDENTIFIERS:
            with self.subTest(query=query):
                reply = self.search_turn(
                    query,
                    action="clarify",
                    topic=None,
                    reason="missing_topic",
                    clarification="identifying_detail",
                )
                self.assertEqual("new_search", reply["plan"]["action"])
                self.assertNotIn("decisions", reply["plan"])
                if fmt:
                    self.assertEqual(
                        [fmt], reply["state"]["formats"]["include"]
                    )
                self.assert_outcome(reply, area, labels)

    def test_omissions_name_each_place_once(self):
        for (query, area, labels), mode in product(
            OMISSIONS, ("stripped", "clear")
        ):
            with self.subTest(query=query, mode=mode):
                self.assert_outcome(
                    self.search_turn(query, **_decisions(query, mode)),
                    area,
                    labels,
                )
        for query, area, labels in OMISSIONS[:2]:
            start = self.search_turn(query)
            fields = _decisions(query, "set", labels[0])
            reply = self.search_turn(query, start, **fields)
            self.assert_outcome(reply, area, labels)

    def test_names_and_real_places_on_followup(self):
        topic = "Keelung Ember vessel maintenance sheets"
        start = self.search_turn(topic, topic=topic)
        for query, area, guarded in (
            ("另外查屏東沿海的宜蘭號渡輪引擎保養資料", "10013", "宜蘭"),
            ("Keelung Ember vessel logs off Yilan", "10002", "Keelung"),
            ("查花蓮各大學的館藏舊報紙清單", "10015", None),
            ("Hualien Local University journals", "10015", None),
        ):
            with self.subTest(query=query):
                reply = self.search_turn(
                    query, start, **_decisions(query, "clear")
                )
                self.assert_outcome(reply, area, guarded=guarded)

    def test_negated_and_implicit_restrictions_keep_all_cards(self):
        for (query, name), mode in product(
            (
                ("潮池藻類地圖，不限花蓮", "花蓮"),
                ("潮池藻類地圖，不只花蓮", "花蓮"),
                ("潮池藻類地圖，不一定要只限花蓮", "花蓮"),
                ("Tide pool maps, not Hualien only", "Hualien"),
                ("Tide pool maps, not just Hualien only", "Hualien"),
                (
                    "Do not, even now, only show Hualien",
                    "Hualien",
                ),
                ("Can I get tide pool maps from Hualien?", "Hualien"),
            ),
            ("none", "set"),
        ):
            with self.subTest(query=query, mode=mode):
                reply = self.search_turn(
                    query, topic="tide pools", **_decisions(query, mode, name)
                )
                self.assert_outcome(reply, "10015")
                self.assertEqual(5, len(reply["search"]["cards"]))
