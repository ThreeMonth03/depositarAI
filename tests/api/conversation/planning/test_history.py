"""Check the filters and periods of current and earlier searches."""

from depositarai.api.conversation.wire.types import SearchState
from tests.support.dataset_fixtures import formats as format_state

from .fixtures import PlannerHTTPCase


class ConversationHTTPTests(PlannerHTTPCase):
    def test_a_new_subject_shows_which_limits_survived(self):
        before = {
            "topic": "降雨",
            "place": "prefer:66000",
            "time": {"start": "2020", "end": "2020"},
        }
        result, _ = self.planned_turn(
            "那風速呢", {"kind": "replace", "topic": "風速"}, state=before
        )
        self.assertEqual("ok", result["status"])
        self.assertEqual("風速", result["state"]["topic"])
        self.assertIn("風速", self.retrieved()["query"])
        changes = result["changes"]
        self.assertEqual("prefer:66000", changes["kept"]["place"])
        self.assertEqual("2020", changes["kept"]["time"]["start"])
        self.assertNotIn("place", changes["removed"])
        self.assertIsNone(changes["removed"]["time"])

    def test_a_message_returns_to_an_earlier_search_with_its_filters(self):
        newer = {"topic": "潮間帶", "formats": format_state(["CSV"])}
        older = {"topic": "潮間帶", "time": {"start": "2015", "end": "2018"}}
        for query, plan, expected in (
            (
                "回到最早的潮間帶",
                {"kind": "refine", "topic": None, "back_to": 2},
                older,
            ),
            (
                "回到剛才的潮間帶，改成 PDF",
                {
                    "kind": "refine",
                    "topic": None,
                    "back_to": 1,
                    "roles": {"1": "only"},
                },
                newer | {"formats": format_state(["PDF"])},
            ),
        ):
            with self.subTest(query=query):
                result, messages = self.planned_turn(
                    query, plan, earlier_searches=[newer, older]
                )
                self.assertEqual("ok", result["status"])
                self.assertEqual(
                    SearchState.model_validate(expected).model_dump(),
                    result["state"],
                )
                self.assertEqual([], result["notices"])
                self.assertEqual(["1", "2"], [*messages[0]["earlier"]])
                self.assertIn("潮間帶", self.retrieved()["query"])
        removed = result["changes"]["removed"]
        self.assertEqual("2011", removed["time"]["start"])

    def test_a_return_restores_what_the_planner_would_end(self):
        """The page compares with the search before, so it can't show this."""
        older = {"topic": "潮間帶", "time": {"start": "2015", "end": "2018"}}
        for file_format in ("keep", "remove"):
            limits = {"period": "remove", "file format": file_format}
            with self.subTest(limits=limits):
                result, _ = self.planned_turn(
                    "回到潮間帶，其他條件不變",
                    {"kind": "refine", "back_to": 1, "limits": limits},
                    state={"topic": "風速", "formats": format_state(["CSV"])},
                    earlier_searches=[older],
                )
                self.assertEqual("ok", result["status"])
                self.assertEqual(
                    SearchState.model_validate(older).model_dump(),
                    result["state"],
                )

    def test_the_roles_fit_the_search_that_returns(self):
        """The planner can lift or join what only one search has."""
        wind = {"topic": "風速", "time": {"start": "2024", "end": "2024"}}
        maps = {"topic": "洪水圖"}
        csv = {"formats": format_state(["CSV"])}
        lifts = "回到洪水圖，不限 CSV 了", "back to 洪水圖, no longer only CSV"
        joins = "回到洪水圖，PDF 也要", "back to 洪水圖, PDF too"
        only = "回到洪水圖，只要 PDF", "back to 洪水圖, but as PDF"
        lost = ["未套用的條件：CSV。"]
        for (queries, role), earlier_has_it, formats, notices in (
            ((lifts, "remove"), True, None, []),
            ((lifts, "remove"), False, None, lost),
            ((joins, "also"), True, ["CSV", "PDF"], []),
            # Nothing is in force there, so PDF joins nothing.
            ((joins, "also"), False, ["PDF"], []),
            ((only, "only"), True, ["PDF"], []),
            ((only, "only"), False, ["PDF"], []),
        ):
            state, earlier = (
                (wind, maps | csv) if earlier_has_it else (wind | csv, maps)
            )
            for query in queries:
                with self.subTest(query=query, earlier=earlier):
                    result, _ = self.planned_turn(
                        query,
                        {
                            "kind": "refine",
                            "topic": None,
                            "back_to": 1,
                            "roles": {"1": role},
                        },
                        state=state,
                        earlier_searches=[earlier],
                    )
                    self.assertEqual("ok", result["status"])
                    self.assertEqual("洪水圖", result["state"]["topic"])
                    self.assertIsNone(result["state"]["time"])
                    found = result["state"]["formats"]
                    self.assertEqual(formats, found and found["include"])
                    self.assertEqual(notices, result["notices"])

    def test_the_roles_fit_the_search_in_force_without_a_return(self):
        wind = {"topic": "風速", "formats": format_state(["PDF"])}
        plain = {"topic": "風速"}
        maps = {"topic": "洪水圖", "formats": format_state(["CSV"])}
        for query, role, state, notices in (
            ("PDF", "only", plain, []),
            ("PDF 也要", "also", plain, []),
            ("取消 CSV", "remove", wind, ["未套用的條件：CSV。"]),
        ):
            with self.subTest(query=query):
                result, _ = self.planned_turn(
                    query,
                    {"kind": "refine", "topic": None, "roles": {"1": role}},
                    state=state,
                    earlier_searches=[maps],
                )
                self.assertEqual("ok", result["status"])
                self.assertEqual(
                    ["PDF"], result["state"]["formats"]["include"]
                )
                self.assertEqual(notices, result["notices"])

    def test_words_that_make_the_subject_too_long_are_named(self):
        """Nobody can see from a long subject that the last words are gone."""
        long = "水鳥 " + "a" * 500
        added = "冬天飛來的族群數量"
        for query, back_to, roles, include in (
            (f"加上{added}", None, {}, None),
            (f"加上{added}，只要 CSV", None, {"1": "only"}, ["CSV"]),
            (f"回到水鳥，加上{added}", 1, {}, None),
        ):
            plan = {
                "kind": "refine",
                "topic": added,
                "back_to": back_to,
                "roles": roles,
            }
            state = {"topic": "風速" if back_to else long}
            with self.subTest(query=query):
                result, _ = self.planned_turn(
                    query,
                    plan,
                    state=state,
                    earlier_searches=[{"topic": long}],
                )
                self.assertEqual("ok", result["status"])
                self.assertEqual(long, result["state"]["topic"])
                self.assertEqual(
                    [f"未套用的條件：{added}。"], result["notices"]
                )
                found = result["state"]["formats"]
                self.assertEqual(include, found and found["include"])

    def test_a_month_belongs_to_the_year_of_the_search_that_returns(self):
        wind = {"topic": "風速", "time": {"start": "2024", "end": "2024"}}
        maps = {
            "topic": "洪水圖",
            "time": {"start": "2019", "end": "2019"},
            "formats": format_state(["CSV"]),
        }
        plan = {
            "kind": "refine",
            "topic": None,
            "back_to": 1,
            "roles": {"1": "include"},
        }
        for query, earlier, period, notices in (
            ("回到洪水圖，只要3月", maps, "2019-03", []),
            ("back to 洪水圖, but only March", maps, "2019-03", []),
            # Without a year in that search, nobody knows which March it is.
            (
                "回到洪水圖，只要3月",
                {"topic": "洪水圖"},
                None,
                ["未套用的條件：3月。"],
            ),
        ):
            with self.subTest(query=query, period=period):
                result, _ = self.planned_turn(
                    query, plan, state=wind, earlier_searches=[earlier]
                )
                state = result["state"]
                self.assertEqual("洪水圖", state["topic"])
                self.assertEqual(
                    period, state["time"] and state["time"]["start"]
                )
                self.assertEqual(notices, result["notices"])

    def test_a_period_is_whole_in_the_search_that_returns(self):
        """Without a year on the page, March to May is read as two months."""
        maps = {"topic": "洪水圖", "time": {"start": "2019", "end": "2019"}}
        dated = {"start": "2024", "end": "2024"}
        may = ("2019-03", "2019-05")
        day = ("2019-03-05", "2019-03-05")
        for query, year, months, period in (
            ("回到洪水圖，3月到5月就好", None, 2, may),
            ("回到洪水圖，3月到5月就好", dated, 1, may),
            ("back to 洪水圖, but only March to May", None, 2, may),
            ("back to 洪水圖, but only March to May", dated, 1, may),
            ("回到洪水圖，只要3月5日", None, 1, day),
            ("回到洪水圖，只要3月5日", dated, 1, day),
            ("回到洪水圖，3月到5月，CSV 就好", None, 2, may),
        ):
            with self.subTest(query=query, year=year):
                keys = range(1, months + 1 + ("CSV" in query))
                plan = {
                    "kind": "refine",
                    "topic": None,
                    "back_to": 1,
                    "roles": {str(key): "include" for key in keys},
                }
                result, _ = self.planned_turn(
                    query,
                    plan,
                    state={"topic": "風速", "time": year},
                    earlier_searches=[maps],
                )
                state = result["state"]
                found = state["time"]["start"], state["time"]["end"]
                self.assertEqual(period, found)
                self.assertEqual("CSV" in query, bool(state["formats"]))
                self.assertEqual([], result["notices"])

    def test_two_roles_for_one_period_leave_it_open(self):
        plan = {
            "kind": "refine",
            "topic": None,
            "back_to": 1,
            "roles": {"1": "include", "2": "exclude"},
        }
        maps = {"topic": "洪水圖", "time": {"start": "2019", "end": "2019"}}
        result, _ = self.planned_turn(
            "回到洪水圖，3月到5月就好",
            plan,
            state={"topic": "風速"},
            earlier_searches=[maps],
        )
        self.assertEqual("2019", result["state"]["time"]["start"])
        self.assertEqual(["未套用的條件：3月到5月。"], result["notices"])
