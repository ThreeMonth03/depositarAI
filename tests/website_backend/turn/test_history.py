"""Check which searches can be revisited and what a restore uses."""

import copy
from typing import Any
from unittest.mock import patch

from depositarai.api.conversation.wire.types import ShownRecord
from tests.support.dataset_fixtures import (
    IDS,
    SHOWN_RECORDS,
    formats,
    report,
    without_first_dataset,
)
from tests.support.web_support import FakeUpstream

from .fixtures import TurnFixture


class WebHTTPTests(TurnFixture):
    def test_an_unchanged_search_replaces_the_one_before(self):
        backend = self.use_conversation_engine()
        self.turn(query="找氣候資料")
        backend.plan = {"kind": "refine", "topic": None}
        response = self.turn(query="改找沙丘，格式照舊", version=1)
        self.assertEqual(200, response.status_code, response.text)
        reply = response.json()
        self.assertEqual([2], reply["search_versions"])
        self.assertIn(
            "search_unchanged",
            [notice["code"] for notice in reply["result"]["notices"]],
        )

    def test_question_about_an_earlier_list_keeps_the_current_one(self):
        backend = self.use_conversation_engine()
        for version, topic in enumerate(("公車", "水質", "自行車道")):
            backend.plan = {"kind": "new_search", "topic": topic}
            reply = self.turn(query=topic, version=version)
            self.assertEqual(200, reply.status_code)
        self.assertNotIn("earlier_topics", self.upstream.calls[0])
        self.assertNotIn("earlier_topics", self.upstream.calls[1])
        session = self.store.get(self.token)
        session.focused_dataset_id = session.previous_dataset_ids[0]
        before = copy.deepcopy(session)
        backend.calls.clear()
        backend.plan = {"kind": "record_question"}
        backend.plan |= {"words": "公車的", "list": "公車"}
        shown = [ShownRecord(rank=1, dataset_id=IDS[0], title="自行車道")]
        question = "公車的第二筆是什麼資料？"
        with patch(SHOWN_RECORDS, return_value=shown):
            reply = self.turn(query=question, version=3).json()
        self.assertEqual(4, reply["version"])
        self.assertEqual([1, 2, 3], reply["search_versions"])
        result = reply["result"]
        self.assertEqual(1, result["earlier_search_version"])
        self.assertIn("公車", result["message"]["text"])
        self.assertIsNone(result["search"])
        self.assertNotIn("quotes", result)
        self.assertNotIn("catalog_sources", result)
        self.assertEqual(
            ["水質", "公車"], self.upstream.calls[-1]["earlier_topics"]
        )
        self.assertEqual(
            ["scope", "conversation_plan", "conversation_plan"],
            [op for op, *_ in backend.calls],
        )
        self.assertEqual(before.state, session.state)
        self.assertEqual(before.history, session.history)
        self.assertEqual(before.retrieval_text, session.retrieval_text)
        self.assertEqual(
            before.previous_dataset_ids, session.previous_dataset_ids
        )
        self.assertEqual(before.focused_dataset_id, session.focused_dataset_id)
        self.assertEqual(4, session.version)

    def test_restore_uses_the_saved_search_and_then_the_fresh_results(self):
        backend = self.use_conversation_engine()
        backend.plan["roles"] = {"CSV": "include"}
        first = self.turn(query="找氣候資料，只要 CSV").json()
        saved = self.store.get(self.token).state
        self.assertEqual(["CSV"], saved.formats.include)
        group = first["condition_editor"]["ids"]["formats_include"]
        second = self.edit({"op": "remove", "id": group}).json()
        self.assertEqual([1, 2], second["search_versions"])
        self.assertIsNone(second["result"]["state"]["formats"])
        status = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(200, status.status_code)
        resume = status.json()["resume"]
        self.assertEqual(2, resume["version"])
        self.assertEqual(
            [first["result"]["state"], second["result"]["state"]],
            [search["state"] for search in resume["searches"]],
        )
        self.assertNotIn("retrieval_text", str(resume))
        self.assertNotIn("cards", str(resume))

        original = backend.retrieve.side_effect
        backend.retrieve.side_effect = without_first_dataset
        edit = {"op": "restore", "version": 1}
        restored = self.edit(edit, version=2).json()
        self.assertEqual(3, restored["version"])
        self.assertEqual(first["result"]["state"], restored["result"]["state"])
        self.assertEqual(3, len(self.upstream.calls))
        session = self.store.get(self.token)
        self.assertEqual((IDS[1],), session.previous_dataset_ids)
        self.assertIsNone(session.message)
        self.assertIsNone(session.focused_dataset_id)
        self.assertIsNone(session.record_question)
        self.assertEqual(saved, session.state)
        self.assertNotIn("previous_message", self.upstream.calls[-1])
        self.assertNotIn("previous_dataset_ids", self.upstream.calls[-1])
        backend.retrieve.side_effect = original
        backend.plan = {
            "kind": "refine",
            "topic": None,
            "roles": {"2021 年": "include"},
        }
        later = self.turn(query="只要 2021 年", version=3).json()
        self.assertEqual(saved.topic, later["result"]["state"]["topic"])
        self.assertEqual(
            ["CSV"], later["result"]["state"]["formats"]["include"]
        )
        self.assertEqual(
            [IDS[1]], self.upstream.calls[-1]["previous_dataset_ids"]
        )

    def test_two_questions_with_one_topic_are_two_searches(self):
        backend = self.use_conversation_engine()
        backend.plan = {"kind": "new_search", "topic": "現場照片"}
        looked_for = []
        for version, query in enumerate(
            ("吊橋健檢的現場照片", "水庫清淤的現場照片")
        ):
            reply = self.turn(query=query, version=version).json()
            looked_for.append(self.store.get(self.token).retrieval_text.query)
            # The page mustn't say that the second one changes nothing.
            self.assertEqual([], reply["result"]["notices"])
        self.assertEqual([1, 2], reply["search_versions"])
        self.assertEqual("現場照片 吊橋健檢的現場照片", looked_for[0])
        restored = self.edit({"op": "restore", "version": 1}, version=2)
        self.assertEqual(200, restored.status_code, restored.text)
        session = self.store.get(self.token)
        self.assertEqual(looked_for[0], session.retrieval_text.query)
        # The restored search takes the place of the one that it repeats.
        self.assertEqual([2, 3], restored.json()["search_versions"])

    def test_a_year_from_a_message_or_a_button_is_one_search(self):
        backend = self.use_conversation_engine()
        backend.plan["roles"] = {"2020 年": "include"}
        reply = self.turn(query="找氣候資料，2020 年").json()
        for version, year in enumerate((2021, 2020), start=1):
            edit = {
                "op": "update",
                "id": reply["condition_editor"]["ids"]["time"],
                "value": {
                    "group": "time",
                    "start_year": year,
                    "end_year": year,
                },
            }
            reply = self.edit(edit, version).json()
        # The first answer had the year 2020 too.
        self.assertEqual([2, 3], reply["search_versions"])

    def test_a_filter_after_an_empty_page_looks_for_the_same_words(self):
        backend = self.use_conversation_engine()
        backend.plan = {
            "kind": "new_search",
            "topic": "現場照片",
            "roles": {"CSV": "include"},
        }
        backend.retrieval = report(
            None, count=0, conditions={"formats": formats(["CSV"])}
        )
        empty = self.turn(query="吊橋健檢的現場照片，CSV").json()
        self.assertEqual([], empty["result"]["search"]["cards"])
        backend.plan = {"kind": "refine", "roles": {"1": "remove"}}
        backend.retrieval = None
        backend.calls.clear()
        self.turn(query="不限格式", version=1).raise_for_status()
        (sent,) = [p for op, p, _ in backend.calls if op == "retrieve"]
        self.assertEqual("現場照片 吊橋健檢的現場照片", sent["query"])

    def test_restore_twice_and_forward(self):
        self.use_conversation_engine()
        first = self.turn(query="找氣候資料").json()
        add = {
            "op": "add",
            "value": {"group": "time", "start_year": 2021, "end_year": 2021},
        }
        second = self.edit(add).json()
        third = self.edit(
            {
                "op": "add",
                "value": {
                    "group": "formats_include",
                    "values": ["PDF"],
                    "mode": "any",
                },
            },
            version=2,
        ).json()
        self.assertEqual([1, 2, 3], third["search_versions"])
        for version, target, expected in (
            (3, 2, second),
            (4, 1, first),
            (5, 3, third),
        ):
            reply = self.edit({"op": "restore", "version": target}, version)
            self.assertEqual(200, reply.status_code, reply.text)
            self.assertEqual(
                expected["result"]["state"], reply.json()["result"]["state"]
            )
        self.assertEqual([4, 5, 6], reply.json()["search_versions"])
        self.assert_edit_error(
            {"op": "restore", "version": 1},
            "earlier_search_unavailable",
            version=6,
        )
        self.assertEqual(6, len(self.upstream.calls))
        self.client.delete("/api/session", headers=self.headers)
        self.assert_edit_error(
            {"op": "restore", "version": 4},
            "session_expired",
            version=6,
            status=410,
        )

    def test_only_search_turns_are_available_to_restore(self):
        self.use_conversation_engine()
        self.turn()
        self.edit({"op": "repeat"})
        self.upstream.status = "rejected"
        self.upstream.reason = "off_topic"

        async def refused(payload: dict[str, Any], *keys: Any, **options: Any):
            return await FakeUpstream.turn(
                self.upstream, payload, *keys, **options
            )

        self.upstream.turn = refused
        reply = self.turn(query="寫一首詩", version=2).json()
        self.assertEqual(3, reply["version"])
        self.assertEqual([2], reply["search_versions"])
        self.assert_edit_error(
            {"op": "restore", "version": 3},
            "earlier_search_unavailable",
            version=3,
        )

    def test_restore_rejects_forged_replaced_and_unknown_versions(self):
        self.use_conversation_engine()
        self.turn()
        self.edit({"op": "repeat"})
        edit = {"op": "restore", "version": 2}
        for field in ({"state": {}}, {"retrieval_text": {}}, {"query": "水"}):
            self.assert_edit_error(
                {**edit, **field}, "invalid_condition_edit", version=2
            )
            self.assert_edit_error(
                edit, "invalid_condition_edit", version=2, **field
            )
        # "More results" of the first search took its place.
        for target in (1, 3):
            self.assert_edit_error(
                {**edit, "version": target},
                "earlier_search_unavailable",
                version=2,
            )
        self.assert_edit_error(edit, "session_changed", version=1, status=409)
        self.assertEqual(2, len(self.upstream.calls))
