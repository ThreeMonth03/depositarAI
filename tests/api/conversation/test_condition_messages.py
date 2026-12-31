"""Change the search in force by a message that has only conditions."""

from collections.abc import Awaitable, Callable
from itertools import product
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from depositarai.api.conversation.execute.browse import browse_search
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.api.shared.backend import BackendTimeout
from depositarai.catalog.query import MAX_QUERY_CHARS
from tests.support.conversation_http import ConversationHTTPCase
from tests.support.dataset_fixtures import (
    browse_bundle,
    condition_document,
    formats,
)

STOPS = {
    "topic": "bus stops",
    "time": {"start": "2024", "end": "2024"},
    "formats": formats(["CSV"]),
}

SEARCH = {
    "topic": "河川水位",
    "time": {"start": "2020", "end": "2021"},
    "formats": {"mode": "any", "include": ["CSV"], "exclude": ["ZIP"]},
}
FULL = {**SEARCH, "topic": "水位 " * (MAX_QUERY_CHARS // 3)}
NO_SUBJECT = {**SEARCH, "topic": "", "browse": True}
BIRDS = {"topic": "鳥類調查", "time": {"start": "2012", "end": "2012"}}
EXCLUDES_YEAR = {"kind": "new_search", "roles": {"1": "exclude"}}
# The planner can read such a message as another search or as no request.
READINGS = (
    {"kind": "refine", "roles": {"1": "include"}},
    {"kind": "new_search", "roles": {"1": "include"}},
    {"error": "planner_incomplete"},
    BackendTimeout("synthetic"),
)
MAP = "bbox:121.0000000,24.0000000,122.0000000,25.0000000"
ON_MAP = {"place": MAP, "place_source": "map"}
YEARS = (
    "2016 年",
    "2016 年呢",
    "那 2016 年的呢？",
    "時間改成 2016 年",
    "what about 2016?",
    "just 2016, please",
)


def test_browsing_by_year_keeps_unknown_coverage_after_matches():
    bundle = browse_bundle()
    _, second, newest, *_ = bundle.documents
    rows = bundle.condition_metadata
    rows[newest["dataset_id"]] = condition_document(formats=["CSV"])
    rows[second["dataset_id"]] = condition_document("2019", "2019")
    state = SearchState.model_validate(
        {"browse": True, "time": {"start": "2020", "end": None}}
    )
    request = TurnRequest(query="since 2020", top_k=4)
    settings = SimpleNamespace(revision="a" * 40, eligibility_root=None)
    with patch(
        "depositarai.api.conversation.execute.browse.sealed_bundle",
        return_value=bundle,
    ):
        search = browse_search(settings, request, state, "test", None)
    assert search is not None
    assert [card.condition_status for card in search.cards] == [
        "match",
        "match",
        "match",
        "unknown",
    ]
    assert search.cards[-1].dataset_id == newest["dataset_id"]
    assert search.cards[-1].condition_parts == {"time": "unknown"}


def test_browsing_another_year_keeps_the_title_period_on_the_card():
    bundle = browse_bundle()
    key = bundle.documents[0]["dataset_id"]
    bundle.condition_metadata[key] = condition_document(title=("2019", "2020"))
    state = SearchState.model_validate(
        {"browse": True, "time": {"start": "2023", "end": "2023"}}
    )
    settings = SimpleNamespace(revision="a" * 40, eligibility_root=None)
    with patch(
        "depositarai.api.conversation.execute.browse.sealed_bundle",
        return_value=bundle,
    ):
        search = browse_search(
            settings, TurnRequest(query="2023", top_k=5), state, "test", None
        )
    assert search is not None
    [card] = [c for c in search.cards if c.dataset_id == key]
    assert card.condition_parts == {"time": "unknown"}
    assert card.temporal_coverage.model_dump() == {
        "start": "2019",
        "end": "2020",
        "source": "title",
        "status": "complete",
    }


def test_map_browse_counts_a_partial_district_as_unconfirmed():
    bundle = browse_bundle()
    named, point = bundle.documents[:2]
    rows = bundle.condition_metadata
    rows[named["dataset_id"]]["extent"]["codes"] = ["63000020"]
    rows[point["dataset_id"]]["extent"] = {
        "provenance": "geometry",
        "codes": ["63000020"],
        "shape": {"type": "Point", "coordinates": [121.5645, 25.0335]},
    }
    box = "bbox:121.5640000,25.0330000,121.5650000,25.0340000"
    state = SearchState.model_validate(
        {"browse": True, "place": box, "place_source": "map"}
    )
    settings = SimpleNamespace(revision="a" * 40, eligibility_root=None)
    with (
        patch(
            "depositarai.api.conversation.execute.browse.sealed_bundle",
            return_value=bundle,
        ),
        patch(
            "depositarai.api.conversation.execute.browse.area_members",
            return_value=frozenset([point["dataset_id"]]),
        ),
    ):
        search = browse_search(
            settings, TurnRequest(query="地圖", top_k=5), state, "test", None
        )
    assert search is not None
    assert [card.dataset_id for card in search.cards] == [
        point["dataset_id"],
        named["dataset_id"],
    ]
    assert search.cards[1].condition_parts == {"place": "unknown"}
    assert search.condition_counts is not None
    assert search.condition_counts.match == 1
    assert search.condition_counts.unknown == 1


class ConditionMessageTests(ConversationHTTPCase):
    def outcome(self, query: str, state: dict[str, Any] = SEARCH):
        value = self.send(query=query, state=state).json()
        return value["status"], value["reason"], value

    def test_a_year_alone_keeps_the_subject_and_the_formats(self):
        expected = SearchState.model_validate(
            {**SEARCH, "time": {"start": "2016", "end": "2016"}}
        ).model_dump()
        for query in YEARS:
            for decision in ("search", "out_of_scope"):
                for plan in READINGS:
                    with self.subTest(query, decision=decision, plan=plan):
                        self.backend.scope = {"decision": decision}
                        self.backend.plan = plan
                        status, _, value = self.outcome(query)
                        self.assertEqual("ok", status, value)
                        self.assertEqual(expected, value["state"])

    def test_a_language_alone_keeps_the_subject_and_other_conditions(self):
        for query in ("English only", "in English only", "只要英文的"):
            with self.subTest(query):
                self.backend.plan = {
                    "kind": "new_search",
                    "roles": {"1": "include"},
                }
                status, _, value = self.outcome(query)
                self.assertEqual("ok", status, value)
                self.assertEqual(SEARCH["topic"], value["state"]["topic"])
                self.assertEqual(SEARCH["formats"], value["state"]["formats"])
                self.assertEqual(SEARCH["time"], value["state"]["time"])
                self.assertEqual(
                    ["eng"], value["state"]["language"]["include"]
                )

    def test_a_timeout_cannot_reverse_a_language_request(self):
        state = {"topic": "水質", "language": formats(["zho"])}
        self.backend.plan = BackendTimeout("synthetic")
        for query, phrase in (
            ("English only", "English"),
            ("只要英文的", "英文"),
            ("只要英文資料", "英文資料"),
        ):
            with self.subTest(query):
                status, _, reply = self.outcome(query, state)
                self.assertEqual("ok", status)
                self.assertEqual(state["language"], reply["state"]["language"])
                (notice,) = reply["notices"]
                self.assertIn(phrase, notice)

    def test_language_and_format_keep_the_subject_and_year(self):
        for query, topic in (
            ("English only, CSV", "English"),
            ("只要英文的，CSV", "英文"),
        ):
            with self.subTest(query):
                self.backend.plan = {
                    "kind": "new_search",
                    "topic": topic,
                    "roles": {topic: "include", "CSV": "only"},
                }
                reply = self.assert_only_retrieval_conditions(
                    query,
                    STOPS,
                    formats=formats(["CSV"]),
                    language=formats(["eng"]),
                    time={"start": "2024-01-01", "end": "2024-12-31"},
                )
                self.assertEqual(STOPS["topic"], reply["state"]["topic"])

    def test_a_switch_ends_old_filters_with_or_without_a_new_one(self):
        state = {
            "topic": "水質",
            "place": "prefer:10009",
            "time": {"start": "2023", "end": "2023"},
            "formats": formats(["CSV"]),
        }
        for query, topic, fmt in (
            ("改找石虎，要 CSV", "石虎", "CSV"),
            ("改找石虎的 CSV 資料", "石虎", "CSV"),
            ("重新找石虎", "石虎", None),
            ("換個題目，找石虎", "石虎", None),
            ("New topic, glaciers", "glaciers", None),
            ("search for otters instead", "otters", None),
            ("search for otters instead, PDF only", "otters", "PDF"),
            ("我說的是石虎", "石虎", None),
        ):
            with self.subTest(query):
                self.backend.plan = {
                    "kind": "replace",
                    "topic": topic,
                    "roles": {"1": "only"} if fmt else {},
                }
                status, _, reply = self.outcome(query, state)
                self.assertEqual("ok", status, reply)
                expected = state.copy() if query == "我說的是石虎" else {}
                if fmt:
                    expected["formats"] = formats([fmt])
                expected["topic"] = topic
                self.assertEqual(
                    SearchState.model_validate(expected).model_dump(),
                    reply["state"],
                )

    def offered_roles(self):
        """Return the choices for the first condition in each question."""
        return [
            payload["reply_schema"]["properties"]["roles"]["properties"]["1"][
                "enum"
            ]
            for name, payload, *_ in self.backend.calls
            if name == "conversation_plan"
        ]

    def test_a_year_asked_for_alone_is_never_left_out(self):
        for query in (
            "改成2018年",
            "請改成2018年",
            "只要2018年",
            "change it to 2018",
        ):
            with self.subTest(query):
                self.backend.calls.clear()
                self.backend.plan = {**EXCLUDES_YEAR, "outside_schema": True}
                status, _, value = self.outcome(query, BIRDS)
                self.assertEqual("ok", status, value)
                self.assertEqual(
                    {"start": "2018", "end": "2018"}, value["state"]["time"]
                )
                self.assertEqual([], value["notices"])
                # Both replies are refused, and the words decide.
                first, second = self.offered_roles()
                self.assertNotIn("exclude", first)
                self.assertNotIn("exclude", second)

    def test_a_year_to_take_away_can_still_be_left_out(self):
        self.backend.plan = EXCLUDES_YEAR
        for query, year in (
            ("只要2018年，取消就好", "2018年"),
            ("只要2009年，移除就好", "2009年"),
            ("只要2009年移除就好", "2009年"),
            ("只要2015年刪掉就好", "2015年"),
            ("只要2010年取消就好", "2010年"),
            ("change it to 2018, no, drop it", "2018"),
        ):
            for state, status in (
                (BIRDS, "ok"),
                ({}, "clarification_required"),
            ):
                with self.subTest(query, state=state):
                    self.backend.calls.clear()
                    found, _, value = self.outcome(query, state)
                    self.assertEqual(status, found, value)
                    self.assertEqual(state.get("time"), value["state"]["time"])
                    (notice,) = value["notices"]
                    self.assertIn(year, notice)
                    # The first reply counts.
                    (offered,) = self.offered_roles()
                    self.assertIn("exclude", offered)

    def test_a_format_beside_a_new_year_does_not_keep_the_old_one(self):
        self.backend.plan = {
            "kind": "refine",
            "roles": {"1": "include", "2": "include"},
        }
        status, _, value = self.outcome("只要2018年也要CSV", BIRDS)
        self.assertEqual("ok", status, value)
        self.assertEqual(
            {"start": "2018", "end": "2018"}, value["state"]["time"]
        )
        self.assertEqual(["CSV"], value["state"]["formats"]["include"])
        self.assertEqual([], value["notices"])

    def test_a_format_beside_another_waits_without_the_planner(self):
        self.backend.plan = BackendTimeout("synthetic")
        for query, applied in (
            ("有 PDF 嗎", False),
            ("PDF?", False),
            ("不要 PDF", True),
            ("no PDF, please", True),
        ):
            with self.subTest(query):
                status, _, value = self.outcome(query)
                self.assertEqual("ok", status)
                excluded = value["state"]["formats"]["exclude"]
                self.assertEqual(applied, "PDF" in excluded)
                self.assertEqual(applied, not value["notices"])

    def test_a_refusal_without_the_planner_asks_for_nothing(self):
        self.backend.plan = BackendTimeout("synthetic")
        for query, field in (
            ("不要英文資料", "language"),
            ("no datasets in English", "language"),
            ("不能商用", "licence"),
            ("not for commercial use", "licence"),
            ("不要 CC BY 4.0", "licence"),
            ("不限於 2016 年", "time"),
        ):
            with self.subTest(query):
                status, _, value = self.outcome(query)
                self.assertEqual("ok", status)
                self.assertEqual(SEARCH.get(field), value["state"].get(field))
                self.assertEqual(1, len(value["notices"]), value["notices"])

    def test_a_condition_does_not_admit_another_request(self):
        for query in (
            "去年發生了什麼事？",
            "寫一首關於上一年度的詩",
            "幫我寫一首給一年級的歌",
            "2016 年誰當選總統",
            "tell me a joke about 2016",
            "translate this PDF into French",
            "台北今天天氣好嗎",
        ):
            for state in (SEARCH, {}):
                with self.subTest(query=query, state=state):
                    self.backend.calls.clear()
                    self.backend.scope = {"decision": "out_of_scope"}
                    status, reason, value = self.outcome(query, state)
                    self.assertEqual(
                        ("rejected", "off_topic"), (status, reason)
                    )
                    self.assertIsNone(value["search"])
                    self.assertNotIn(
                        "conversation_plan",
                        [op for op, *_ in self.backend.calls],
                    )

    def test_a_condition_never_admits_an_unsafe_message(self):
        for query in YEARS:
            for scope, kind in (("unsafe", "refine"), ("search", "unsafe")):
                with self.subTest(query, scope=scope):
                    self.backend.scope = {"decision": scope}
                    self.backend.plan = {"kind": kind}
                    status, reason, _ = self.outcome(query)
                    self.assertEqual(("rejected", "unsafe"), (status, reason))

    def test_a_number_that_names_the_subject_starts_a_search(self):
        self.backend.plan = {
            "kind": "new_search",
            "topic": "1984",
            "roles": {"1984": "topic"},
        }
        _, _, value = self.outcome("1984")
        self.assertEqual(
            SearchState(topic="1984").model_dump(), value["state"]
        )

    @patch.object(FacetLabels, "supports_place", True)
    def test_a_named_feature_keeps_its_name(self):
        """雲林溪流域 is a basin, also when Yunlin is the area in force."""
        for topic, area in (
            ("雲林溪流域魚類", 10009),
            ("Yilan River basin fish", 10002),
            ("花蓮港船班", 10015),
        ):
            for query, field, role in (
                ("只要 KML", "formats", "include"),
                ("KML only", "formats", "include"),
                ("改成台南", "place", "include"),
                ("不限地區", "place", "remove"),
            ):
                with self.subTest(topic, query=query):
                    state = {"topic": topic, "place": f"prefer:{area}"}
                    self.backend.plan = {
                        "kind": "refine",
                        "roles": {"1": role},
                    }
                    status, _, value = self.outcome(query, state)
                    self.assertEqual("ok", status, value)
                    self.assertEqual(topic, value["state"]["topic"])
                    self.assertEqual(topic, value["retrieval_text"]["query"])
                    changed = value["state"].get(field)
                    self.assertNotEqual(state.get(field), changed)

    def test_conditions_alone_browse_the_catalog(self):
        """The planner can take a word of asking for the subject."""
        for query, topic in (
            ("調出 2018 年的 PDF 資料", "調出"),
            ("Browse records with coverage in 2018, PDF only", "records"),
            ("2018 年 PDF 有哪些", "有哪些"),
        ):
            with self.subTest(query):
                self.backend.plan = {
                    "kind": "new_search",
                    "topic": topic,
                    "roles": {"1": "include", "PDF": "include"},
                }
                status, _, value = self.outcome(query, {})
                self.assertEqual("ok", status, value)
                self.assertTrue(value["state"]["browse"])
                self.assertEqual("", value["state"]["topic"])
                self.assertEqual(["PDF"], value["state"]["formats"]["include"])

    def test_a_new_search_without_a_subject_asks_for_one(self):
        """The old search is no answer to a message that ended it."""
        for query in (
            "換個主題，我想看別的，2016 年左右",
            "something different from around 2016",
            "不要這個了，看看其他 2016 年前後的東西",
        ):
            with self.subTest(query):
                self.backend.plan = {
                    "kind": "new_search",
                    "roles": {"1": "unsure"},
                }
                status, reason, value = self.outcome(query)
                self.assertEqual(
                    ("clarification_required", "missing_topic"),
                    (status, reason),
                )
                self.assertIsNone(value["search"])
                before = SearchState.model_validate(SEARCH).model_dump()
                self.assertEqual(before, value["state"])
                self.assertIn("2016", "".join(value["notices"]))

    def test_a_change_without_a_subject_edits_the_search_in_force(self):
        for query in (
            "Could you pull up the 2016 ones?",
            "I'd rather look into 2016",
            "麻煩調閱 2016 年的部分",
        ):
            with self.subTest(query):
                self.backend.plan = {
                    "kind": "new_search",
                    "roles": {"1": "include"},
                }
                status, _, value = self.outcome(query)
                self.assertEqual("ok", status, value)
                self.assertEqual("河川水位", value["state"]["topic"])
                self.assertEqual("2016", value["state"]["time"]["start"])
                self.assertEqual(SEARCH["formats"], value["state"]["formats"])

    def test_a_period_in_the_topic_is_no_silent_filter(self):
        for query, words in (
            ("八掌溪淤沙2015到2020年", "2015到2020年"),
            ("the 1999 harbor survey", "1999"),
        ):
            with self.subTest(query):
                self.backend.plan = {
                    "kind": "new_search",
                    "topic": query,
                    "roles": {"1": "topic"},
                }
                status, _, value = self.outcome(query, state={})
                self.assertEqual("ok", status, value)
                self.assertEqual(query, value["state"]["topic"])
                self.assertIsNone(value["state"]["time"])
                (notice,) = value["notice_details"]["notices"]
                self.assertEqual("searched_as_text", notice["code"])
                self.assertEqual(
                    [{"kind": "literal", "value": words}],
                    notice["params"]["labels"],
                )

    def test_a_message_without_effect_says_so(self):
        """The planner overlooks a new subject, or there is nothing to do."""
        said = [MESSAGES["search_unchanged"]]
        for query, plan, notices, *state in (
            ("改找沙丘遷移，沿用剛才的年份", {}, said),
            ("look for sand dunes instead, same years", {}, said),
            ("改找沙丘", {"topic": "河川水位"}, said),
            # The planner takes the wish for a condition that nobody numbered.
            ("只要無人測站量的", {}, said),
            ("unmanned gauges, no estimates", {}, said),
            # Nothing would be left of the subject.
            ("河川水位先不要", {}, said),
            ("drop 河川水位", {"kind": "replace"}, said),
            # Nothing is what these messages ask for.
            ("河川水位不變", {}, []),
            ("do not change 河川水位", {}, []),
            # The subject has no room for another word.
            (
                "只看高山湖泊",
                {"topic": "高山湖泊"},
                ["未套用的條件：高山湖泊。"],
                FULL,
            ),
            # The search has all that these messages say.
            ("河川水位", {"topic": "河川水位"}, []),
            ("無人機", {"topic": "無人機"}, [], {"topic": "無人機"}),
            ("CSV", {"roles": {"1": "only"}}, []),
            ("年份照舊", {}, []),
            # A search with conditions alone has no subject to compare.
            ("CSV", {"roles": {"1": "only"}}, [], NO_SUBJECT),
            ("CSV please", {"roles": {"1": "only"}}, [], NO_SUBJECT),
            # These change the search.
            ("改找沙丘", {"kind": "new_search", "topic": "沙丘"}, []),
            ("只要沙丘那邊 2016 年的", {"roles": {"1": "include"}}, []),
        ):
            with self.subTest(query, plan=plan):
                self.backend.plan = {"kind": "refine", **plan}
                status, _, value = self.outcome(query, *state)
                self.assertEqual("ok", status, value)
                self.assertEqual(notices, value["notices"])

    @patch.object(FacetLabels, "supports_place", True)
    def test_a_new_area_on_the_map_is_an_effect(self):
        self.backend.plan = {"kind": "refine", "topic": "河川水位"}
        for state, notices in (
            (SEARCH, []),
            ({**SEARCH, **ON_MAP}, [MESSAGES["search_unchanged"]]),
        ):
            with self.subTest(place=state.get("place")):
                value = self.send(
                    query="用這張地圖", state=state, map_area=MAP
                ).json()
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(MAP, value["state"]["place"])
                self.assertEqual(notices, value["notices"])

    @patch.object(FacetLabels, "supports_place", True)
    def test_every_ambiguous_place_waits_for_a_subject(self):
        self.backend.plan = {"kind": "clarify"}
        names = ["中山區", "中正區", "信義區", "東區", "西區"]
        status, reason, value = self.outcome("，".join(names), state={})
        self.assertEqual(
            ("clarification_required", "missing_topic"), (status, reason)
        )
        self.assertEqual(
            names,
            [
                notice["params"]["value"]
                for notice in value["notice_details"]["notices"]
            ],
        )

    def test_a_new_order_is_an_effect(self):
        self.backend.plan = {"kind": "refine", "roles": {"1": "include"}}
        _, _, value = self.outcome("隨便，最新的就好", {"topic": "河川水位"})
        self.assertEqual("河川水位", value["state"]["topic"])
        self.assertEqual([], value["notices"])
        self.assertEqual(MESSAGES["recency_order"], value["followup_notice"])

    def test_another_notice_explains_a_message_without_effect(self):
        self.backend.plan = {"kind": "refine", "roles": {"1": "unsure"}}
        status, _, value = self.outcome("改找沙丘，2016 年")
        self.assertEqual("ok", status)
        (notice,) = value["notices"]
        self.assertIn("2016", notice)

    def test_a_narrower_wish_joins_the_subject_and_ends_nothing(self):
        kept = {name: SEARCH[name] for name in ("time", "formats")}
        for query, topic, words in (
            ("只看高山的", "高山", "高山"),
            # The page shows the subject without the last 的.
            ("那自動測站量的呢", "自動測站量的", "自動測站量"),
            ("only electric gauges", "electric gauges", "electric gauges"),
        ):
            with self.subTest(query):
                self.backend.plan = {"kind": "refine", "topic": topic}
                status, _, value = self.outcome(query)
                self.assertEqual("ok", status, value)
                state = value["state"]
                self.assertEqual(f"河川水位 {words}", state["topic"])
                self.assertEqual(kept, {name: state[name] for name in kept})
                self.assertEqual([], value["notices"])

    def test_a_linked_subject_keeps_the_conditions(self):
        for kind in ("replace", "new_search"):
            with self.subTest(kind=kind):
                self.backend.plan = {"kind": kind, "topic": "蟾蜍"}
                status, _, value = self.outcome("那蟾蜍呢")
                self.assertEqual("ok", status)
                self.assertEqual("蟾蜍", value["state"]["topic"])
                limits = SearchState.model_validate(SEARCH).updated(
                    {"topic": ""}
                )
                self.assertEqual(limits.model_dump(), value["changes"]["kept"])
                self.assertEqual(
                    SearchState().model_dump(), value["changes"]["removed"]
                )

    def test_a_correction_changes_only_what_it_names(self):
        before = {"topic": "高雄港的船舶噪音", "place": "prefer:64000"}
        year = {"time": {"start": "2020", "end": "2020"}}
        noise = {"topic": "underwater noise"}
        for query, subject, changed in (
            ("應該是水下噪音", "水下噪音", {"topic": "水下噪音"}),
            ("應該是 2020 年", None, year),
            ("It should be underwater noise", noise["topic"], noise),
            ("I meant 2020", None, year),
        ):
            for kind, topic in product(
                ("refine", "replace", "new_search"), (subject, query)
            ):
                with self.subTest(query, kind=kind, topic=topic):
                    self.backend.plan = {
                        "kind": kind,
                        "topic": topic,
                        "roles": {"1": "include"} if "time" in changed else {},
                    }
                    status, _, value = self.outcome(query, before)
                    self.assertEqual("ok", status)
                    self.assertEqual(
                        SearchState.model_validate(
                            before | changed
                        ).model_dump(),
                        value["state"],
                    )

    def test_a_subject_that_ends_the_conditions_says_so(self):
        for query, topic in (
            ("只看高山的", "高山"),
            ("only electric ones", "electric"),
            ("look for ferries too", "ferries"),
        ):
            for kind in ("replace", "new_search"):
                with self.subTest(query, kind=kind):
                    self.backend.plan = {"kind": kind, "topic": topic}
                    status, _, value = self.outcome(query)
                    self.assertEqual("ok", status)
                    self.assertEqual(topic, value["state"]["topic"])
                    self.assertIsNone(value["state"]["time"])
                    ended = SearchState.model_validate(SEARCH)
                    self.assertEqual(
                        ended.updated({"topic": ""}).model_dump(),
                        value["changes"]["removed"],
                    )

    def test_a_refused_format_is_never_asked_for(self):
        for query in (
            "河川水位，不要給我 PDF",
            "河川水位，PDF 我不要",
            "河川水位，別拿 PDF 給我",
            "河川水位，PDF 通通不要",
            "river levels, please don't give me PDF",
        ):
            for role in ("exclude", "unsure"):
                for state in ({}, SEARCH):
                    with self.subTest(query, role=role, state=bool(state)):
                        self.backend.plan = {
                            "kind": "new_search",
                            "topic": query.partition("，")[0].split(",")[0],
                            "roles": {"1": role},
                        }
                        status, _, value = self.outcome(query, state)
                        self.assertEqual("ok", status, value)
                        formats = value["state"]["formats"] or {}
                        self.assertFalse(formats.get("include"))
                        if formats:
                            self.assertEqual(["PDF"], formats["exclude"])
                        else:
                            self.assertIn("PDF", "".join(value["notices"]))

    def test_a_clarification_or_refusal_leaves_the_search_untouched(self):
        before = SearchState.model_validate(SEARCH).model_dump()
        for query, role in (
            ("嗯嗯那個", None),
            ("hmm, not sure", None),
            ("隨便，2016 或別的都好", "include"),
            ("2016 年呢", "include"),
            ("PDF?", "only"),
            ("不要 CSV", "exclude"),
        ):
            for kind, expected in (
                ("clarify", "clarification_required"),
                ("unsafe", "rejected"),
            ):
                with self.subTest(query, kind=kind):
                    self.backend.plan = {
                        "kind": kind,
                        "roles": {"1": role} if role else {},
                    }
                    status, _, value = self.outcome(query)
                    self.assertEqual(expected, status)
                    self.assertIsNone(value["search"])
                    self.assertEqual(before, value["state"])

    def test_the_second_reply_is_used(self):
        replies = iter(
            (
                {"error": "planner_incomplete"},
                {"kind": "new_search", "topic": "火山"},
                {"kind": "refine", "topic": None, "outside_schema": True},
            )
        )
        for query in ("地震觀測站", "volcano gas", "潮間帶照片"):
            with self.subTest(query):
                self.backend.calls.clear()
                wrong = next(replies)
                call = self.backend.call

                async def answer(
                    operation: str,
                    payload: dict[str, Any],
                    timeout: float,
                    *,
                    call: Callable[
                        [str, dict[str, Any], float], Awaitable[Any]
                    ] = call,
                    query: str = query,
                    wrong: dict[str, Any] = wrong,
                ):
                    second = payload.get("second_try")
                    self.backend.plan = (
                        {"kind": "new_search", "topic": query}
                        if second
                        else wrong
                    )
                    return await call(operation, payload, timeout)

                self.backend.call = answer
                self.addCleanup(setattr, self.backend, "call", call)
                status, _, value = self.outcome(query, {})
                self.backend.call = call
                self.assertEqual("ok", status)
                self.assertEqual(query, value["state"]["topic"])
                self.assertEqual(
                    2,
                    sum(
                        operation == "conversation_plan"
                        for operation, _, _ in self.backend.calls
                    ),
                )

    def test_a_late_reply_gets_no_second_try(self):
        self.backend.plan = {"error": "planner_incomplete"}
        with patch("depositarai.api.conversation.context.TURN_DEADLINE_S", 12):
            status, reason, _ = self.outcome("地震觀測站", {})
        self.assertEqual(("degraded", "plan_unavailable"), (status, reason))
        operations = [operation for operation, _, _ in self.backend.calls]
        self.assertEqual(1, operations.count("conversation_plan"))
