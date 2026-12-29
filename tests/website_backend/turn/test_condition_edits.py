"""Check which condition edits the browser can submit."""

from pathlib import Path
from typing import Any
from unittest.mock import patch

from depositarai.api.conversation.actions import EditConditions
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.api.shared.config import Settings
from tests.support.dataset_fixtures import (
    IDS,
    PLAN,
    ConversationFixture,
    formats,
)
from tests.support.web_support import ORIGIN

from .fixtures import TurnFixture


class WebHTTPTests(TurnFixture):
    def test_unsupported_notice_and_kept_conditions_reach_the_browser(self):
        backend = ConversationFixture()
        backend.plan = {
            **PLAN,
            "topic": "河岸護欄",
            "roles": {"2018 年": "include", "CSV": "include"},
        }
        engine = ConversationEngine(
            Settings(
                "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
            ),
            backend,
        )

        async def run(payload: dict[str, Any], *_keys: Any):
            return await engine.turn(
                TurnRequest.model_validate(payload), "test"
            )

        limit = "檔案大小小於 36 MB"
        with patch.object(self.upstream, "turn", side_effect=run):
            first = self.turn(query="找 2018 年河岸護欄 CSV")
            backend.plan = {"kind": "refine", "topic": None}
            second = self.turn(query=f"{limit}，保留年份", version=1)
        self.assertEqual(200, first.status_code, first.text)
        self.assertEqual(200, second.status_code, second.text)
        initial = first.json()["result"]
        value = second.json()["result"]
        self.assertEqual("ok", value["status"], value)
        self.assertEqual(initial["state"], value["state"])
        self.assertEqual(
            initial["search"]["applied_conditions"],
            value["search"]["applied_conditions"],
        )
        self.assertEqual(
            {"start": "2018", "end": "2018"}, value["state"]["time"]
        )
        self.assertEqual(formats(["CSV"]), value["state"]["formats"])
        self.assertIn(
            f"未套用的條件：「{limit}」。目前無法依此篩選，未套用。",
            [notice["text"] for notice in value["notices"]],
        )

    def test_an_edited_period_keeps_its_month_and_day(self):
        self.use_conversation_engine()
        self.turn(query="找氣候資料")
        period = {"start": "2024-02", "end": "2025-03-15"}
        years = {"group": "time", "start_year": 2024, "end_year": 2025}
        added = self.edit({"op": "add", "value": {**years, "period": period}})
        self.assertEqual(200, added.status_code, added.text)
        self.assertEqual(period, added.json()["result"]["state"]["time"])
        chip = added.json()["condition_editor"]["ids"]["time"]
        widened = self.edit(
            {"op": "update", "id": chip, "value": years}, version=2
        )
        self.assertEqual(
            {"start": "2024-01-01", "end": "2025-12-31"},
            widened.json()["result"]["state"]["time"],
        )

    def test_a_browser_cannot_set_what_an_edit_starts_from(self):
        self.assertEqual(200, self.turn().status_code)
        for field in (
            {"previous_message": "not 4.2 builds"},
            {"previous_dataset_ids": [IDS[0]]},
        ):
            for edit, extra in (
                ({"op": "repeat"}, field),
                ({"op": "repeat", **field}, {}),
            ):
                with self.subTest(edit=edit, extra=extra):
                    self.assert_edit_error(
                        edit, "invalid_condition_edit", **extra
                    )
            self.assertEqual(422, self.turn(version=1, **field).status_code)
        self.assertEqual(1, len(self.upstream.calls))

    def test_condition_ids_are_session_and_turn_bound(self):
        initial = self.turn().json()["condition_editor"]["ids"][
            "formats_include"
        ]
        other = self.store.create()
        self.store.get(other).state = self.store.get(self.token).state
        self.store.get(other).version = 1
        foreign = self.store.condition_ids(self.store.get(other))[
            "formats_include"
        ]
        for invalid in ("formats_include", "0" * 64, foreign, None):
            with self.subTest(invalid=invalid):
                self.assert_edit_error(
                    {"op": "remove", "id": invalid}, "invalid_condition_id"
                )
        self.turn(version=1)
        old = {"op": "remove", "id": initial}
        self.assert_edit_error(old, "session_changed", status=409)
        self.assert_edit_error(old, "invalid_condition_id", version=2)
        self.assertEqual(2, len(self.upstream.calls))
        self.assertEqual(2, self.store.get(self.token).version)

    def test_condition_edit_does_not_accept_client_state_or_arbitrary_values(
        self,
    ):
        ids = self.turn().json()["condition_editor"]["ids"]
        add = {
            "op": "add",
            "value": {
                "group": "time",
                "start_year": 2024,
                "end_year": 2024,
            },
        }
        for fields in (
            {"query": "氣候"},
            {"state": {"topic": "水質"}},
            {"retrieval_text": {"query": "水質"}},
        ):
            self.assert_edit_error(add, "invalid_condition_edit", **fields)
        for value in (
            {"group": "time", "start_year": "2024", "end_year": 2024},
            {"group": "time", "start_year": 1599, "end_year": None},
            {"group": "formats_exclude", "values": ["WEBP"]},
            {"group": "formats_exclude", "values": ["CSV"]},
            {"group": "extensions_exclude", "values": ["rar"]},
        ):
            self.assert_edit_error(
                {"op": "add", "value": value}, "invalid_condition_edit"
            )
        self.assert_edit_error(
            {
                "op": "update",
                "id": ids["formats_include"],
                "value": add["value"],
            },
            "invalid_condition_id",
        )
        self.assertEqual(1, len(self.upstream.calls))
        self.assertEqual(1, self.store.get(self.token).version)

    def test_format_tool_exposes_and_applies_catalog_heic(self):
        self.use_conversation_engine()
        first = self.turn(query="查水質影像")
        self.assertEqual(200, first.status_code, first.text)
        tools = first.json()["condition_editor"]
        self.assertIn("HEIC", tools["formats"])
        response = self.edit(
            {
                "op": "add",
                "value": {
                    "group": "formats_include",
                    "mode": "any",
                    "values": ["HEIC"],
                },
            }
        )
        self.assertEqual(200, response.status_code, response.text)
        search = response.json()["result"]["search"]
        self.assertEqual(
            {"mode": "any", "include": ["HEIC"], "exclude": []},
            search["applied_conditions"]["formats"],
        )

    @patch.object(FacetLabels, "supports_place", True)
    @patch.object(FacetLabels, "supports_place", True)
    def test_place_choice_belongs_to_the_current_search(self):
        backend = self.use_conversation_engine(rerank_enabled=True)
        backend.plan = {
            **PLAN,
            "topic": "道路",
            "roles": {
                "中正區": "include",
                "2022 年": "include",
                "CSV": "include",
            },
        }
        first = self.turn(query="找中正區附近 2022 年的道路，只要 CSV")
        self.assertEqual(200, first.status_code, first.text)
        result = first.json()["result"]
        self.assertNotIn("place_choices", result["state"])
        notice = next(
            n for n in result["notices"] if n["code"] == "ambiguous_place"
        )
        self.assertEqual(["10017010", "63000050"], notice["params"]["codes"])
        value = {"group": "place_choice", "name": "中正區", "code": "63000050"}
        for wrong in (
            {"code": "63000030"},
            {"name": "東區"},
            {"area": "county:63000050"},
        ):
            self.assert_edit_error(
                {"op": "add", "value": value | wrong},
                "invalid_condition_edit",
            )
        self.assertEqual(1, len(self.upstream.calls))
        backend.calls.clear()
        edit = {"op": "add", "value": value}
        reply = self.edit(edit)
        self.assertEqual(200, reply.status_code, reply.text)
        changed = reply.json()["result"]
        state = changed["state"]
        self.assertEqual("道路", state["topic"])
        self.assertEqual("near:63000050", state["place"])
        self.assertEqual(result["state"]["time"], state["time"])
        self.assertEqual(["CSV"], state["formats"]["include"])
        self.assertEqual(
            state["place"], changed["search"]["applied_conditions"]["place"]
        )
        self.assertEqual(
            ["retrieve", "rerank"],
            [op for op, *_ in backend.calls if op != "condition_states"],
        )
        self.assertFalse(
            any(op.startswith("conversation_") for op, *_ in backend.calls)
        )
        self.assert_edit_error(edit, "invalid_condition_edit", version=2)

    def test_preference_chip_round_trips_and_removes_without_filtering(self):
        with patch.object(FacetLabels, "supports_place", True):
            backend = self.use_conversation_engine()
            self.assert_preference_session(backend)

    def assert_preference_session(self, backend: ConversationFixture):
        self.token = self.client.post(
            "/api/session", json={}, headers={"Origin": ORIGIN}
        ).json()["token"]
        self.headers["Authorization"] = "Bearer " + self.token
        topic = "coastal erosion"
        preference = f"prefer:{10002}"
        backend.plan = {
            **PLAN,
            "topic": topic,
            "roles": {"Yilan County": "include"},
        }
        first = self.reference_turn("Find Yilan County coastal erosion", 0)
        self.assertEqual(preference, first.state.place)
        self.assertEqual(preference, first.search.applied_conditions.place)
        self.assertIsNone(first.search.parsed_conditions.place)
        self.assertTrue(
            all(
                card.condition_status == "not_checked"
                for card in first.search.cards
            )
        )
        backend.plan = {
            "kind": "refine",
            "topic": None,
            "roles": {"CSV": "include"},
        }
        second = self.reference_turn("只要 CSV", 1)
        self.assertEqual(preference, second.state.place)
        self.assertEqual(preference, second.search.applied_conditions.place)
        self.assertTrue(
            all(
                "place" not in payload["conditions"]
                for op, payload, _ in backend.calls
                if op in {"retrieve", "condition_states"}
            )
        )
        tools = self.store.get(self.token)
        ids = self.store.condition_ids(tools)
        removed = self.edit({"op": "remove", "id": ids["place"]}, version=2)
        self.assertEqual(200, removed.status_code, removed.text)
        self.assertNotIn("place", removed.json()["result"]["state"])

    def test_catalog_followups_preserve_toolbar_conditions(self):
        backend = self.use_conversation_engine()
        original = self.start_reference_session(backend, "CSV")
        vocab = {
            "publisher": frozenset({"海岸研究中心"}),
            "data_type": frozenset({"影像"}),
            "language": frozenset({"英文"}),
        }
        with patch.object(
            EditConditions, "catalog_values", return_value=vocab
        ) as catalog:
            edited = self.edit(
                {
                    "op": "add",
                    "value": {
                        "group": "publisher_include",
                        "values": ["海岸研究中心"],
                    },
                }
            )
        self.assertEqual(200, edited.status_code, edited.text)
        catalog.assert_awaited_once()
        applied = self.store.get(self.token).state
        self.assertEqual(original.time, applied.time)
        self.assertEqual(original.formats, applied.formats)
        self.assertEqual(["海岸研究中心"], applied.publisher.include)

        backend.plan = {
            "kind": "refine",
            "topic": None,
            "roles": {"英文資料": "include"},
        }
        reply = self.reference_turn("只要英文資料，不要海岸研究中心的", 2)
        self.assertEqual(applied.publisher, reply.state.publisher)
        self.assertEqual(applied.time, reply.state.time)
        self.assertEqual(applied.formats, reply.state.formats)
        self.assertEqual(["eng"], reply.state.language.include)
        self.assertEqual(reply.state, self.store.get(self.token).state)
        # The filter still asks for the publisher that the message refuses.
        self.assertEqual(["未套用的條件：排除 海岸研究中心。"], reply.notices)
