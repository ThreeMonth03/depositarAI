"""Replay conversation refinements and replacements through the API."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from search.api.conversation.wire_types import SearchState
from search.api.retrieval.engine import RetrievalEngine
from search.transport.version import CONVERSATION_CONTRACT_VERSION
from tests.support.conversation_http import (
    ConversationHTTPCase,
    slot_replies,
)
from tests.support.dataset_fixtures import IDS

pytestmark = pytest.mark.image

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

    @slot_replies("single")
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

    def test_r1_localized_browse_uses_the_provenance_contract(self):
        for query in (TAIPEI, "列出台北市的資料集"):
            with self.subTest(query=query):
                self.assertEqual(
                    "text", self.browse(query)["state"]["place_source"]
                )
                self.assertEqual(20, CONVERSATION_CONTRACT_VERSION)

    def test_r2_named_year_to_present_uses_the_verified_clock(self):
        for query in (
            "List datasets from last year to now",
            "List datasets from last year until now",
            "List datasets from last year to present",
            "List datasets from last year on",
            "列出從去年到現在的資料集",
            "列出从去年至今的数据集",
        ):
            with self.subTest(query=query):
                state = self.browse(query)["state"]
                self.assertTrue(state["browse"])
                self.assertEqual(
                    {"start": "2025-01-01", "end": "2026-09-18"}, state["time"]
                )
        for query, topic in (
            ("Find rainfall data from last year to now", "rainfall"),
            ("找從去年至今的雨量資料", "雨量"),
        ):
            with self.subTest(query=query):
                state = self.new_search(query, topic)
                self.assertEqual(topic, state["topic"])
                self.assertEqual(
                    {"start": "2025-01-01", "end": "2026-09-18"}, state["time"]
                )

    @slot_replies("single")
    def test_r3_legacy_map_box_resumes_without_an_area_omission(self):
        box = "bbox:120.0000000,22.0000000,121.0000000,23.0000000"
        for query, time in (
            ("Newer ones please", "keep"),
            ("只看2015年的", YEAR),
        ):
            with self.subTest(query=query):
                reply = self.planned(
                    query, previous={"topic": KITES, "place": box}, time=time
                )
                self.assertEqual(box, reply["state"]["place"])
                self.assertEqual("map", reply["state"]["place_source"])
                self.assertNotIn(
                    "conditions_omitted", str(reply["notice_details"])
                )

    @slot_replies("include_only")
    def test_r4_result_references_refine_the_prior_search(self):
        air, zh = "air quality", "空氣品質"
        hourly = "hourly air quality"
        monthly = "monthly air quality"
        with_coords = "the ones with station coordinates"
        coords = "air quality station coordinates"
        for query, prior, topic, expected in (
            ("Instead find the newest ones", air, "the newest ones", air),
            ("Instead find more ones", air, "more ones", air),
            ("Instead find more recent ones", air, None, air),
            ("Instead find the CSV ones", air, None, air),
            ("Find the newer ones instead", air, None, air),
            ("Show me the hourly ones instead", air, None, air),
            ("改找比較新的", zh, None, zh),
            ("改找更新的資料", zh, None, zh),
            ("改找英文的", zh, None, zh),
            ("改找每小時的", zh, None, zh),
            ("Instead find only the hourly ones", air, hourly, hourly),
            ("Show me the hourly ones instead", air, hourly, hourly),
            ("Instead find the monthly ones", air, monthly, monthly),
            (f"Instead find {with_coords}", air, coords, coords),
            ("Instead find the hourly ones", "", "hourly", "hourly"),
            ("只要每小時的", zh, "每小時空氣品質", "每小時空氣品質"),
            ("改找每月的", zh, "每月空氣品質", "每月空氣品質"),
        ):
            previous = SearchState(topic=prior, browse=not prior, **FILTERS)
            refined = SearchState(topic=expected, **FILTERS).model_dump()
            for action in ("new_search", "refine") if topic else ("refine",):
                with self.subTest(query=query, action=action, topic=topic):
                    state = self.planned(
                        query,
                        previous=previous.model_dump(),
                        topic=topic,
                        action=action,
                    )["state"]
                    self.assertEqual(refined, state)

    @slot_replies("include_only")
    def test_r4_subject_references_keep_the_planner_action(self):
        air = "air quality"
        csv = {"formats": FILTERS["formats"]}
        for query, topic, kept in (
            ("Instead find the ones about PM2.5", "PM2.5", {}),
            ("Instead find the ones about earthquakes", "earthquakes", {}),
            ("Show me the ones about rainfall instead", "rainfall", {}),
            ("Instead find the CSV ones about rainfall", "rainfall", csv),
            ("Instead find the one about typhoons", "typhoons", {}),
            (
                "Instead find the ones with earthquake records",
                "earthquake records",
                {},
            ),
        ):
            for action, expected in (
                ("new_search", SearchState(topic=topic, **kept)),
                ("refine", SearchState(topic=f"{air} {topic}", **FILTERS)),
            ):
                with self.subTest(query=query, action=action):
                    prior = SearchState(topic=air, **FILTERS).model_dump()
                    state = self.planned(
                        query, previous=prior, topic=topic, action=action
                    )["state"]
                    self.assertEqual(expected.model_dump(), state)
        prior = SearchState(topic="空氣品質", **FILTERS).model_dump()
        state = self.new_search("改找關於地震的", "地震", prior)
        self.assertEqual(SearchState(topic="地震").model_dump(), state)

    @slot_replies("include_only")
    def test_r4_csv_reference_changes_only_the_format(self):
        previous = SearchState(
            topic=KITES, **{**FILTERS, "formats": {"include": ["PDF"]}}
        )
        expected = SearchState(topic=KITES, **FILTERS).model_dump()
        for query in ("Instead find the CSV ones", "改找CSV的"):
            with self.subTest(query=query):
                self.assertEqual(
                    expected,
                    self.planned(query, previous=previous.model_dump())[
                        "state"
                    ],
                )

    def test_r4_subject_switch_carries_only_requested_conditions(self):
        for query, topic, kept in (
            ("Instead find earthquake data", "earthquake", ()),
            ("Switch to phase one", "phase one", ()),
            ("Switch to Chapter One", "Chapter One", ()),
            ("改找空氣品質", "空氣品質", ()),
            (
                "Instead find earthquakes, keep the same filters",
                "earthquakes",
                FILTERS,
            ),
            (
                "Find earthquakes instead, keep the same filters",
                "earthquakes",
                FILTERS,
            ),
            ("改找地震資料，條件不變", "地震", FILTERS),
            ("改找地震資料，同樣地區", "地震", ("place",)),
        ):
            for action in ("new_search", "refine"):
                with self.subTest(query=query, action=action):
                    prior = SearchState(topic=KITES, **FILTERS).model_dump()
                    reply = self.planned(
                        query, previous=prior, topic=topic, action=action
                    )
                    self.assertEqual(topic, reply["state"]["topic"])
                    for field in FILTERS:
                        self.assertEqual(
                            prior[field] if field in kept else None,
                            reply["state"].get(field),
                        )
                    if kept == FILTERS:
                        self.assertNotIn(
                            "conditions_omitted", str(reply["notice_details"])
                        )

    def test_r5_browse_area_edits_do_not_create_topics(self):
        county = f"county:{63000}"
        previous = {**BROWSE, "place": county}
        for query, place, fmt in (
            ("改成北部", "region:北部", "CSV"),
            ("换成北台湾", "region:北部", "CSV"),
            ("Change it to northern Taiwan", "region:北部", "CSV"),
            ("改成新竹", county, "CSV"),
            ("不限地區，只要PDF", None, "PDF"),
            ("Any area, only PDF", None, "PDF"),
        ):
            with self.subTest(query=query):
                state = self.planned(query, previous=previous)["state"]
                self.assertEqual("", state["topic"])
                self.assertTrue(state["browse"])
                self.assertEqual(place, state.get("place"))
                self.assertEqual(previous["time"], state["time"])
                self.assertEqual([fmt], state["formats"]["include"])

    def test_browse_area_change_is_disclosed_if_membership_fails(self):
        for query, change in (
            ("列出台北市的資料集", "改成高雄市"),
            (TAIPEI, "Change to Kaohsiung City"),
        ):
            with self.subTest(change=change):
                prior = self.browse(query)["state"]
                self.assertEqual(f"county:{63000}", prior["place"])
                with patch(
                    "search.api.conversation.periods.area_members",
                    side_effect=OSError,
                ):
                    reply = self.planned(change, previous=prior)
                self.assertEqual("", reply["state"]["topic"])
                self.assertTrue(reply["state"]["browse"])
                self.assertIsNone(reply["state"].get("place"))
                self.assertIn("未套用的條件：高雄市。", reply["notices"])

    def test_unsupported_directions_use_localizable_region_labels(self):
        for area, name, topic, query in (
            ("Northeastern Taiwan", "東北部", KITES, "Find {} in {}"),
            ("southwestern Taiwan", "西南部", KITES, "Find {} in {}"),
            (
                "Northeastern Taiwan",
                "東北部",
                "紙鳶放飛次數",
                "找{}，地區是{}",
            ),
        ):
            with (
                self.subTest(query=query, area=area),
                patch.object(RetrievalEngine, "supports_place", False),
            ):
                reply = self.planned(
                    query.format(topic, area),
                    action="new_search",
                    topic=topic,
                    decisions={
                        "place": {
                            "operation": "set",
                            "source": "turn",
                            "text": area,
                            "reference": "named",
                            "role": "area",
                        }
                    },
                )
                self.assertEqual(topic, reply["state"]["topic"])
                self.assertIsNone(reply["state"].get("place"))
                self.assertIn(
                    {"kind": "category", "value": f"region {name}"},
                    [
                        label
                        for notice in reply["notice_details"]["notices"]
                        if notice["code"] == "conditions_omitted"
                        for label in notice["params"]["labels"]
                    ],
                )

    def test_hourly_refinement_gives_a_browse_a_subject(self):
        for query, topic in (
            ("改找每小時的", "每小時"),
            ("Instead find the hourly ones", "hourly"),
        ):
            with self.subTest(query=query):
                reply = self.planned(
                    query,
                    previous=BROWSE,
                    decisions={
                        "subject": {
                            "operation": "keep",
                            "source": "previous",
                            "text": "topic",
                        }
                    },
                )
                self.assertEqual(
                    SearchState(topic=topic, **FILTERS).model_dump(),
                    reply["state"],
                )

    def qualifier_catalog(self, *titles):
        self.enterContext(
            patch(
                "search.api.shared.catalog._release_catalog",
                return_value=(None, {title: [IDS[0]] for title in titles}),
            )
        )
        self.enterContext(
            patch(
                "search.api.shared.catalog.withdrawals",
                return_value=SimpleNamespace(ids=set()),
            )
        )

    def test_replacing_qualifier_changes_only_the_cadence(self):
        self.qualifier_catalog()
        for query, previous, proposal, expected in (
            (
                "Instead find the daily ones",
                "hourly air quality",
                "daily air quality",
                "daily air quality",
            ),
            ("改找每日的", "每小時空氣品質", "每日空氣品質", "每日空氣品質"),
            ("改找每日的", "每小时空气质量", "每日空气质量", "每日空气质量"),
        ):
            for action in ("new_search", "refine"):
                with self.subTest(
                    query=query, previous=previous, action=action
                ):
                    self.backend.calls.clear()
                    reply = self.planned(
                        query,
                        previous=SearchState(
                            topic=previous, **FILTERS
                        ).model_dump(),
                        topic=proposal,
                        action=action,
                    )
                    self.assertEqual(
                        SearchState(topic=expected, **FILTERS).model_dump(),
                        reply["state"],
                    )
                    payload = next(
                        p
                        for op, p, _ in self.backend.calls
                        if op == "retrieve"
                    )
                    self.assertEqual(expected, payload["query"])

    def test_replacing_qualifier_uses_the_literal_edit(self):
        self.qualifier_catalog()
        for query, previous, expected in (
            (
                "Find the monthly ones instead",
                "air quality hourly",
                "air quality monthly",
            ),
            ("改成每月的", "每小時空氣品質", "每月空氣品質"),
            ("换成每年的", "每小时空气质量", "每年空气质量"),
        ):
            with self.subTest(query=query):
                reply = self.planned(
                    query, previous={"topic": previous}, topic=None
                )
                self.assertEqual(expected, reply["state"]["topic"])

    def test_subject_set_replaces_a_qualifier_without_a_switch_cue(self):
        self.qualifier_catalog()
        for query, previous, expected in (
            ("daily ones", "hourly air quality", "daily air quality"),
            ("每日的", "每小時空氣品質", "每日空氣品質"),
            ("每天的", "每小时空气质量", "每天空气质量"),
        ):
            with self.subTest(query=query):
                reply = self.planned(
                    query,
                    previous=SearchState(
                        topic=previous, **FILTERS
                    ).model_dump(),
                    topic=expected,
                    decisions={
                        "subject": {
                            "operation": "set",
                            "source": "turn",
                            "text": query,
                        }
                    },
                )
                self.assertEqual(
                    SearchState(topic=expected, **FILTERS).model_dump(),
                    reply["state"],
                )

    def test_qualifier_from_a_different_facet_is_added(self):
        self.qualifier_catalog()
        for query, previous, added in (
            ("Focus on daily updates", "hourly air quality", "daily updates"),
            ("只看每日更新的", "每小時空氣品質", "每日更新"),
            ("只看每月更新的", "每小时空气质量", "每月更新"),
            # A replacement cue reaches the edit, which finds no update
            # cadence to replace.
            (
                "Instead find the ones updated daily",
                "hourly air quality",
                "updated daily",
            ),
            ("改成每日更新的", "每小時空氣品質", "每日更新"),
            ("换成每月更新的", "每小时空气质量", "每月更新"),
        ):
            expected = f"{previous} {added}"
            with self.subTest(query=query):
                reply = self.planned(
                    query,
                    previous=SearchState(
                        topic=previous, **FILTERS
                    ).model_dump(),
                    topic=added,
                )
                self.assertEqual(
                    SearchState(topic=expected, **FILTERS).model_dump(),
                    reply["state"],
                )

    def test_qualifier_edit_keeps_the_other_facet(self):
        self.qualifier_catalog()
        for query, previous, expected in (
            (
                "Instead find the ones updated monthly",
                "hourly air quality updated daily",
                "hourly air quality updated monthly",
            ),
            (
                "改成每月更新的",
                "每小時空氣品質 每日更新",
                "每小時空氣品質 每月更新",
            ),
            (
                "换成每年更新的",
                "每小时空气质量 每日更新",
                "每小时空气质量 每年更新",
            ),
            (
                "Instead find the monthly ones",
                "hourly air quality updated daily",
                "monthly air quality updated daily",
            ),
            ("改成每月的", "每小時空氣品質 每日更新", "每月空氣品質 每日更新"),
            ("换成每月的", "每小时空气质量 每日更新", "每月空气质量 每日更新"),
        ):
            with self.subTest(query=query):
                reply = self.planned(
                    query, previous={"topic": previous}, topic=None
                )
                self.assertEqual(expected, reply["state"]["topic"])

    def test_qualifier_edit_preserves_a_saved_literal_title(self):
        self.qualifier_catalog(
            "hourly air quality bulletin",
            "每小時空氣品質公報",
            "每小时空气质量公报",
        )
        for query, title, proposal, qualifier in (
            (
                "Instead find the daily ones",
                "Hourly Air Quality Bulletin",
                "daily air quality bulletin",
                "daily",
            ),
            ("改成每日的", "每小時空氣品質公報", "每日空氣品質公報", "每日"),
            ("换成每日的", "每小时空气质量公报", "每日空气质量公报", "每日"),
        ):
            with self.subTest(query=query):
                reply = self.planned(
                    query, previous={"topic": title}, topic=proposal
                )
                self.assertEqual(
                    f"{title} {qualifier}", reply["state"]["topic"]
                )

    def test_qualifier_edit_preserves_the_title_with_another_facet(self):
        title = "Hourly Air Quality Bulletin"
        self.qualifier_catalog(title.casefold())
        reply = self.planned(
            "Instead find the daily ones",
            previous={"topic": f"{title} updated weekly"},
            topic="daily air quality bulletin",
        )
        self.assertEqual(
            f"{title} updated weekly daily", reply["state"]["topic"]
        )
        reply = self.planned(
            "Instead find the ones updated monthly",
            previous=reply["state"],
            topic="air quality bulletin updated monthly",
        )
        self.assertEqual(
            f"{title} updated monthly daily", reply["state"]["topic"]
        )

    def test_unavailable_title_catalog_keeps_the_old_qualifier(self):
        self.enterContext(
            patch(
                "search.api.shared.catalog._release_catalog",
                side_effect=OSError("catalog unavailable"),
            )
        )
        for query, previous, expected in (
            (
                "Instead find the daily ones",
                "hourly air quality",
                "hourly air quality daily",
            ),
            ("改成每日的", "每小時空氣品質", "每小時空氣品質 每日"),
            ("换成每日的", "每小时空气质量", "每小时空气质量 每日"),
        ):
            with self.subTest(query=query):
                reply = self.planned(
                    query, previous={"topic": previous}, topic=None
                )
                self.assertEqual(expected, reply["state"]["topic"])

    def test_cross_script_qualifier_edit_takes_the_base_path(self):
        self.qualifier_catalog()
        for query, previous, proposal, splice in (
            (
                "Instead find the daily ones",
                "每小時空氣品質",
                "daily air quality",
                "daily空氣品質",
            ),
            (
                "改成每日的",
                "hourly air quality",
                "daily air quality",
                "每日 air quality",
            ),
            (
                "改为每小时的",
                "每日空氣品質",
                "每小时空气质量",
                "每小时空氣品質",
            ),
        ):
            with self.subTest(query=query):
                state = SearchState(topic=previous, **FILTERS).model_dump()
                reply = self.planned(query, previous=state, topic=proposal)
                with patch(
                    "search.api.conversation.check.action.qualifier_edit",
                    return_value=None,
                ):
                    base = self.planned(query, previous=state, topic=proposal)
                self.assertEqual(base["state"], reply["state"])
                self.assertNotIn(splice, reply["state"]["topic"])

    def test_cadence_inside_a_longer_word_is_not_replaced(self):
        self.qualifier_catalog()
        for query, previous, expected in (
            ("改成每月的", "每年度決算", "每年度決算 每月"),
            ("改为每月的", "每年度决算", "每年度决算 每月"),
            ("改成每日的", "每週期採樣", "每週期採樣 每日"),
        ):
            with self.subTest(query=query, previous=previous):
                reply = self.planned(
                    query, previous={"topic": previous}, topic=None
                )
                self.assertEqual(expected, reply["state"]["topic"])

    def test_qualifier_from_an_old_topic_does_not_survive_a_topic_switch(self):
        for query, previous, topic in (
            (
                "Instead find earthquake data",
                "hourly air quality",
                "earthquake",
            ),
            ("改找地震資料", "每小時空氣品質", "地震"),
            ("改找地震数据", "每小时空气质量", "地震"),
            # The fullmatch keeps a cadence inside a new subject a switch.
            (
                "Instead find daily earthquake data",
                "hourly air quality",
                "daily earthquake",
            ),
            ("改找每日地震資料", "每小時空氣品質", "每日地震"),
            ("改找每日地震数据", "每小时空气质量", "每日地震"),
        ):
            for action in ("new_search", "refine"):
                with self.subTest(query=query, action=action):
                    state = self.planned(
                        query,
                        previous=SearchState(
                            topic=previous, **FILTERS
                        ).model_dump(),
                        topic=topic,
                        action=action,
                    )["state"]
                    self.assertEqual(
                        SearchState(topic=topic).model_dump(), state
                    )
