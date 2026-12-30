"""Check the plans and results recorded for different kinds of turns."""

import tempfile
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from depositarai.api.conversation.app import create_app as create_api
from depositarai.api.conversation.wire.public_replies import MESSAGES
from depositarai.api.conversation.wire.turn_plan import (
    CatalogTurnPlan,
    TurnPlan,
)
from depositarai.api.conversation.wire.turn_replies import (
    AgentAnswer,
    TurnResponse,
)
from depositarai.api.conversation.wire.types import SearchState, ShownRecord
from depositarai.api.shared.config import Settings
from depositarai.extension import Table
from depositarai.trace.contract import TRACE_VERSION, validate_event
from depositarai.website_backend.trace import SearchTrace
from depositarai.website_backend.upstream import Upstream, UpstreamError
from tests.support.dataset_fixtures import IDS, KEY, SHOWN_RECORDS, formats
from tests.support.private_files import private_text
from tests.trace.fixtures import NOTICE_VERSION
from tests.trace.fixtures import event as trace_event

from .fixtures import (
    EngineUpstream,
    LargeReplayBackend,
    ReplayHTTPBridge,
    TraceFixture,
)


class ConsentedWebsiteTests(TraceFixture):
    def test_capture_keeps_four_notices_and_the_followup(self):
        recorded = trace_event()
        trace = SearchTrace(self.settings, self.sink)
        token = self.sessions.create(
            capture=True,
            consented_at=recorded["timestamp"],
            consent_version=NOTICE_VERSION,
        )
        session = self.sessions.get(token)
        snapshot = trace.begin(
            session, {**recorded["input"], "context": recorded["context"]}
        )
        notices = ["A", "B", "C", "D"]
        followup = MESSAGES["recency_order"]
        reply = TurnResponse(
            status="ok",
            message="one dataset",
            state=SearchState.model_validate(recorded["state_after"]),
            plan=TurnPlan.model_validate(recorded["execution"]["plan"]),
            revision="b" * 40,
            notices=notices,
            followup_notice=followup,
        )
        session.state = reply.state
        session.advance_turn()
        trace.finish(session, snapshot, reply, time.monotonic())
        self.assertEqual([], self.sink.gaps)
        self.assertEqual(1, len(self.sink.events))
        self.assertEqual(
            [followup, *notices], self.sink.events[-1]["output"]["notices"]
        )

    def test_two_turns_replay_from_their_executed_plans(self):
        client = self.start(EngineUpstream())
        value, headers = self.session(client)
        self.assertEqual(self.turn(client, headers).status_code, 200)
        self.assertEqual(
            self.turn(
                client, headers, version=1, query="改2023年"
            ).status_code,
            200,
        )
        first, second = [validate_event(value) for value in self.sink.events]
        self.assertEqual(first["state_before"]["topic"], "")
        self.assertEqual(first["state_after"]["time"]["start"], "2024")
        self.assertEqual(second["state_before"], first["state_after"])
        self.assertEqual(second["state_after"]["time"]["start"], "2023")
        self.assertEqual(second["state_after"]["formats"], formats(["CSV"]))
        self.assertEqual(second["input"]["query"], "改2023年")
        for event in (first, second):
            self.assertEqual(TRACE_VERSION, event["trace_version"])
            self.assertEqual("condition_edits", event["execution"]["kind"])
            plan = TurnPlan.model_validate(event["execution"]["plan"])
            replayed = plan.apply(
                SearchState.model_validate(event["state_before"])
            )
            self.assertEqual(event["state_after"], replayed.model_dump())
        edit = second["execution"]["plan"]
        self.assertEqual(
            ("refine", "set", "keep"),
            (edit["action"], edit["time_op"], edit["formats"]),
        )
        search = second["output"]["search"]
        # This fixture's reranker reports an order without scores.
        self.assertIsNone(search["relevant_count"])
        self.assertEqual(
            [None] * len(search["cards"]),
            [card["rerank_score"] for card in search["cards"]],
        )
        self.assertIn("reranker_scores", second["unavailable_trace"])
        self.assertNotIn("executed_plan", second["unavailable_trace"])
        self.assertEqual(search["cards"][0]["rank"], 1)
        self.assertIn("unknown_condition_results_retained", search["warnings"])
        self.assertEqual(second["upstream_request_id"], "upstream-2")
        self.assertEqual(
            second["identities"]["catalog_manifest_sha256"], "b" * 64
        )
        self.assertIsNone(second["identities"]["model_identity"])
        self.assertNotIn("url", search["cards"][0])
        self.assertNotIn("snippet", search["cards"][0])
        self.sessions.get(value["token"]).state.formats.include.clear()
        self.assertEqual(first["state_after"]["formats"], formats(["CSV"]))
        self.assertTrue(second["capture"]["complete"])

    def test_a_catalog_answer_keeps_its_plan_and_the_search(self):
        client = self.start()
        _, headers = self.session(client)
        self.assertEqual(200, self.turn(client, headers).status_code)
        plan = CatalogTurnPlan(
            action="ask_about_identified_record", record_rank=1
        )

        async def answer(payload, *_keys, **_options):
            return TurnResponse(
                status="ok",
                reason="catalog_metadata",
                message="CSV",
                state=SearchState.model_validate(payload["state"]),
                revision="b" * 40,
                plan=plan,
            )

        with patch.object(self.upstream, "turn", answer):
            reply = self.turn(client, headers, version=1, query="格式？")
        self.assertEqual(200, reply.status_code)
        self.assertEqual([], self.sink.gaps)
        recorded = validate_event(self.sink.events[1])
        self.assertEqual(plan.model_dump(), recorded["execution"]["plan"])
        self.assertEqual(recorded["state_before"], recorded["state_after"])

    def test_earlier_question_is_recorded_without_a_new_search(self):
        upstream = EngineUpstream()
        client = self.start(upstream)
        _, headers = self.session(client)
        plans = {
            "氣候": {"kind": "new_search", "topic": "氣候"},
            "公車": {"kind": "new_search", "topic": "公車"},
            "氣候的第一筆是什麼？": {
                "kind": "record_question",
                "words": "氣候的",
                "list": "氣候",
            },
        }
        call = upstream.backend.call

        async def choose(operation, payload, timeout):
            if operation == "conversation_plan":
                upstream.backend.plan = plans[query]
            return await call(operation, payload, timeout)

        shown = [ShownRecord(rank=1, dataset_id=IDS[0], title="公車")]
        with (
            patch(SHOWN_RECORDS, return_value=shown),
            patch.object(upstream.backend, "call", choose),
        ):
            for version, query in enumerate(plans):
                reply = self.turn(
                    client, headers, version=version, query=query
                )
        self.assertEqual(200, reply.status_code)
        self.assertEqual([], self.sink.gaps)
        recorded = validate_event(self.sink.events[2])
        self.assertEqual("earlier_search", recorded["output"]["reason"])
        self.assertIsNone(recorded["output"]["search"])
        self.assertEqual(recorded["state_before"], recorded["state_after"])
        self.assertEqual(1, recorded["execution"]["plan"]["earlier_search"])

    def test_the_answer_of_an_agent_leaves_the_search_in_force(self):
        client = self.start()
        _, headers = self.session(client)
        self.assertEqual(200, self.turn(client, headers).status_code)
        shown = Table(columns=["measure"], rows=[["mean"]])
        answer = AgentAnswer(
            agent="statistics",
            title={"zh": "統計助手", "en": "Statistics"},
            displays=[shown],
        )

        async def turn(payload, *_keys, **_options):
            self.assertEqual("氣候", payload["state"]["topic"])
            return TurnResponse(
                status="ok",
                reason="agent_answer",
                message="平均是 5。",
                state=SearchState.model_validate(payload["state"]),
                revision="b" * 40,
                answer=answer,
            )

        with patch.object(self.upstream, "turn", turn):
            reply = self.turn(client, headers, version=1, query="平均？")
            again = self.turn(client, headers, version=2, query="中位數？")
        result = reply.json()["result"]
        self.assertEqual("平均是 5。", result["message"]["text"])
        self.assertEqual(answer.model_dump(), result["answer"])
        self.assertNotIn("reason", result)
        self.assertEqual(200, again.status_code)
        _, second, _ = self.sink.events
        self.assertEqual("agent_answer", second["output"]["reason"])
        self.assertEqual([], self.sink.gaps)

    def test_condition_edit_captures_the_committed_topic_and_executed_plan(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            key = private_text(Path(directory) / "key", KEY + "\n")
            settings = replace(self.settings, key_file=key)
            source = LargeReplayBackend()
            source.plan["roles"] = {"2024": "include", "CSV": "include"}
            api = create_api(
                Settings(
                    "b" * 40,
                    "b" * 64,
                    Path("/catalog") / ("sha256-" + "1" * 64),
                    key,
                    True,
                    20,
                ),
                source,
            )
            client = self.start(Upstream(settings), settings)
            bridge = ReplayHTTPBridge(api)
            with patch(
                "depositarai.website_backend.upstream.httpx.AsyncClient",
                bridge.client,
            ):
                _, headers = self.session(client)
                first = self.turn(client, headers, top_k=5)
                self.assertEqual(200, first.status_code, first.text)
                condition_id = first.json()["condition_editor"]["ids"]["time"]
                edit = client.post(
                    "/api/turn",
                    headers=headers,
                    json={
                        "version": 1,
                        "edit": {"op": "remove", "id": condition_id},
                    },
                )
                restored = client.post(
                    "/api/turn",
                    headers=headers,
                    json={
                        "version": 2,
                        "edit": {"op": "restore", "version": 1},
                    },
                )
        self.assertEqual(200, edit.status_code, edit.text)
        event = validate_event(self.sink.events[-2])
        self.assertEqual(
            event["state_before"]["topic"], event["input"]["query"]
        )
        self.assertEqual("clear", event["execution"]["plan"]["time_op"])
        self.assertIsNone(event["state_after"]["time"])
        self.assertNotIn(condition_id, str(event))
        self.assertNotEqual("executed", event["stages"]["status"]["Propose"])
        self.assertIsNotNone(event["output"]["search"]["rerank_replay"])

        self.assertEqual(200, restored.status_code, restored.text)
        event = validate_event(self.sink.events[-1])
        self.assertIsNone(event["state_before"]["time"])
        self.assertEqual(
            first.json()["result"]["state"]["time"]["start"],
            event["state_after"]["time"]["start"],
        )
        self.assertEqual("new_search", event["execution"]["plan"]["action"])
        self.assertEqual(
            event["state_after"]["topic"], event["input"]["query"]
        )
        self.assertNotIn("history", event)

    def test_unavailable_attempts_do_not_advance_committed_version(self):
        client = self.start()
        value, headers = self.session(client)
        self.upstream.error = UpstreamError()
        self.assertEqual(self.turn(client, headers).status_code, 503)
        self.upstream.error = None
        self.upstream.status = "unavailable"
        self.assertEqual(self.turn(client, headers).status_code, 503)
        self.upstream.status = "ok"
        self.assertEqual(self.turn(client, headers).status_code, 200)
        # Nobody has judged the words of a turn that has no reply at all.
        self.assertEqual([event["turn"] for event in self.sink.events], [1, 2])
        self.assertEqual(
            [event["output"]["version"] for event in self.sink.events], [0, 1]
        )
        self.assertEqual(self.sessions.get(value["token"]).version, 1)
        self.assertEqual(
            self.sink.events[0]["capture"]["gaps"], ["result_unavailable"]
        )

    def test_clarification_and_rejection_keep_the_state(self):
        client = self.start()
        _, headers = self.session(client)
        self.upstream.status = "clarification_required"
        self.turn(client, headers, query="最近水質")
        self.upstream.status = "rejected"
        self.turn(client, headers, version=1, query="無關問題")
        self.assertEqual(2, len(self.sink.events))
        for event in self.sink.events:
            self.assertEqual(event["state_before"], event["state_after"])
            self.assertIsNone(event["pending_after"])

    def test_a_plain_search_without_a_plan_is_recorded(self):
        self.upstream = EngineUpstream()
        self.upstream.backend.fail = "conversation_plan"
        client = self.start()
        _, headers = self.session(client)
        result = self.turn(client, headers, query="Rain").json()["result"]
        self.assertEqual("degraded", result["status"])
        self.assertEqual("Rain", result["state"]["topic"])
        self.assertEqual([], self.sink.gaps)
        [event] = self.sink.events
        self.assertEqual("Rain", event["state_after"]["topic"])

    def test_degraded_turn_is_a_complete_unchanged_state_record(self):
        client = self.start()
        _, headers = self.session(client)
        self.assertEqual(self.turn(client, headers).status_code, 200)
        self.upstream.status = "degraded"
        response = self.turn(client, headers, version=1, query="只要 PDF")
        self.assertEqual(response.status_code, 200, response.text)
        event = validate_event(self.sink.events[-1])
        self.assertTrue(event["capture"]["complete"], event["capture"])
        self.assertEqual(event["output"]["status"], "degraded")
        self.assertIsNone(event["execution"]["plan"])
        self.assertEqual(event["state_before"], event["state_after"])
        self.assertEqual(event["state_before"], event["output"]["state"])
        self.assertIsNone(event["output"]["search"]["applied_conditions"])

    def test_sink_and_projection_failure_preserve_search_and_mark_gaps(self):
        client = self.start()
        value, headers = self.session(client)
        self.sink.failure = OSError("private sentinel")
        reply = self.turn(client, headers)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(
            reply.json()["trace"]["capture_status"], "unavailable"
        )
        self.assertEqual(self.sessions.get(value["token"]).version, 1)
        self.assertEqual(self.sink.gaps[-1][-1], "unavailable")
        with patch(
            "depositarai.website_backend.trace.SearchTrace.begin",
            side_effect=ValueError,
        ):
            reply = self.turn(client, headers, version=1)
        self.assertEqual(reply.status_code, 200)
        self.assertFalse(self.sessions.get(value["token"]).busy)
        self.assertEqual(self.sessions.get(value["token"]).version, 2)
        self.assertEqual(self.sink.gaps[-1][-1], "projection_invalid")
        self.assertNotIn("private sentinel", reply.text)
