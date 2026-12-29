"""Check how a repeat carries the search and its visible results forward."""

from collections.abc import Mapping
from typing import Any

import httpx

from tests.support.dataset_fixtures import (
    ConversationFixture,
    ranked_with_digests,
    report,
)

from .fixtures import TurnFixture


class WebHTTPTests(TurnFixture):
    def test_repeat_uses_committed_state_and_counts_as_one_turn(self):
        self.store.max_turns = 2
        self.use_conversation_engine()
        first = self.turn(query="找氣候資料")
        self.assertEqual(200, first.status_code, first.text)
        session = self.store.get(self.token)
        retrieval_text = session.retrieval_text.model_dump()
        edit = {"op": "repeat"}
        response = self.edit(edit, top_k=20)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(2, response.json()["version"])
        state = first.json()["result"]["state"]
        self.assertEqual(state, response.json()["result"]["state"])
        sent = self.upstream.calls[-1]
        self.assertEqual(
            (edit, state, 20), (sent["edit"], sent["state"], sent["top_k"])
        )
        self.assertEqual(retrieval_text, sent["retrieval_text"])
        self.assert_edit_error(edit, "turn_limit", status=410, version=2)
        self.assertEqual(2, len(self.upstream.calls))

    def rank_titles(
        self,
        backend: ConversationFixture,
        topic: str,
        scores: Mapping[str, float],
    ):
        """Find one dataset for each title and score it by its title."""
        backend.plan = {"kind": "new_search", "topic": topic}
        backend.retrieval = report(topic, count=len(scores))
        for row, title in zip(
            backend.retrieval["results"], scores, strict=True
        ):
            row["title"] = title
        answer = backend.call

        async def call(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "retrieve":
                backend.retrieval["conditions"] = payload["conditions"]
            if operation != "rerank":
                return await answer(operation, payload, timeout)
            titles = [
                passage.splitlines()[0].removeprefix("Title: ")
                for passage in payload["passages"]
            ]
            return ranked_with_digests([scores[title] for title in titles])

        backend.call = call

    def titles(self, response: httpx.Response):
        self.assertEqual(200, response.status_code, response.text)
        cards = response.json()["result"]["search"]["cards"]
        return [card["title"] for card in cards]

    def test_more_results_leave_out_the_version_that_the_message_excludes(
        self,
    ):
        backend = self.use_conversation_engine(rerank_enabled=True)
        self.rank_titles(
            backend,
            "Nova documentation",
            {
                "Nova 4.2 documentation": 6.0,
                "Nova 5.0 documentation": 5.0,
                "Nova 5.0 tutorials": 4.0,
                "Nova glossary": 3.0,
            },
        )
        first = self.titles(
            self.turn(
                query="Find Nova 5.0 documentation, not 4.2 builds", top_k=2
            )
        )
        self.assertEqual(
            ["Nova 5.0 documentation", "Nova 5.0 tutorials"], first
        )
        for version in (1, 2):
            more = self.titles(self.edit({"op": "repeat"}, version, top_k=20))
            self.assertEqual([*first, "Nova glossary"], more)
        # A click starts a new list, which only the conditions select.
        years = {"group": "time", "start_year": 2020, "end_year": 2025}
        for version, edit, more in (
            (3, {"op": "add", "value": years}, {}),
            (4, {"op": "repeat"}, {"top_k": 20}),
        ):
            listed = self.titles(self.edit(edit, version, **more))
            self.assertIn("Nova 4.2 documentation", listed)

    def test_more_results_keep_the_title_that_the_message_names_first(self):
        backend = self.use_conversation_engine(rerank_enabled=True)
        named = "青溪水溫逐時觀測紀錄"
        self.rank_titles(
            backend,
            "青溪水溫",
            {"青溪水溫年報": 6.0, named: 5.0, "青溪水溫圖集": 4.0},
        )
        first = self.titles(self.turn(query=f"找《{named}》", top_k=2))
        self.assertEqual([named, "青溪水溫年報"], first)
        more = self.titles(self.edit({"op": "repeat"}, top_k=20))
        self.assertEqual([*first, "青溪水溫圖集"], more)

    def test_only_load_more_sends_the_shown_datasets(self):
        self.use_conversation_engine()
        first = self.turn(query="找氣候資料").json()["result"]["search"]
        shown = [card["dataset_id"] for card in first["cards"]]
        years = {"group": "time", "start_year": 2020, "end_year": 2025}
        for version, edit, sent in (
            (1, {"op": "repeat"}, shown),
            (2, {"op": "add", "value": years}, None),
        ):
            with self.subTest(edit=edit):
                self.assertEqual(200, self.edit(edit, version).status_code)
                self.assertEqual(
                    sent, self.upstream.calls[-1].get("previous_dataset_ids")
                )
                self.assertEqual(
                    self.upstream.calls[-1].get("previous_message"),
                    "找氣候資料" if sent else None,
                )

    def test_repeat_rejects_extra_fields_and_requires_a_committed_topic(self):
        edit = {"op": "repeat"}
        self.assert_edit_error(edit, "invalid_condition_edit", version=0)
        self.assertEqual(200, self.turn().status_code)
        for fields in ({"id": "extra"}, {"value": {}}, {"top_k": 20}):
            with self.subTest(fields=fields):
                self.assert_edit_error(
                    {**edit, **fields}, "invalid_condition_edit"
                )
        self.assertEqual(1, len(self.upstream.calls))
        self.assertEqual(1, self.store.get(self.token).version)
