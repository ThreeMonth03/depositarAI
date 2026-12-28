"""Pinned planner identity, request bounds and completion checks without
network.
"""

import json
import unittest
from unittest.mock import Mock

from depositarai.api.shared.model_replies import measure_model_call
from depositarai.api.shared.stage_contract import TurnStages
from depositarai.api.shared.stages import capture_stages
from depositarai.model_policy import PLANNER_MODEL, PLANNER_MODEL_DIGEST
from depositarai.ollama import OPTIONS, AnswerModelClient
from depositarai.transport.http import HTTPResponse


class OllamaTests(unittest.TestCase):
    def transport(
        self,
        *,
        digest=PLANNER_MODEL_DIGEST,
        done_reason="stop",
        metrics=True,
        cached=None,
    ):
        transport = Mock()
        transport.send.side_effect = [
            HTTPResponse(
                200,
                (),
                json.dumps(
                    {"models": [{"name": PLANNER_MODEL, "digest": digest}]}
                ).encode(),
                "unused",
            ),
            HTTPResponse(
                200,
                (),
                json.dumps(
                    {
                        "done": True,
                        "done_reason": done_reason,
                        **(
                            {"prompt_eval_cached_count": cached}
                            if cached is not None
                            else {}
                        ),
                        "message": {
                            "content": '{"action":"clarify","time":null,'
                            '"place":null,"formats":[],"reason":'
                            '"ambiguous_time"}',
                            **(
                                {"thinking": "PRIVATE-THINKING"}
                                if metrics
                                else {}
                            ),
                        },
                        **(
                            {
                                "prompt_eval_count": 1000,
                                "eval_count": 100,
                                "eval_duration": 9876,
                            }
                            if metrics
                            else {}
                        ),
                    }
                ).encode(),
                "unused",
            ),
        ]
        return transport

    def test_generate_uses_caller_contract_with_fixed_budgets_and_no_tools(
        self,
    ):
        transport = self.transport()
        schema = {"type": "object", "required": ["action"]}
        prompt = "Plan a dataset search with the supplied schema."
        result = AnswerModelClient(transport).generate(
            prompt, "找去年水質資料", schema, think="low"
        )
        chat_call = transport.send.call_args_list[1]
        request = chat_call.args[0]
        body = json.loads(request.body)
        self.assertEqual(body["messages"][0]["content"], prompt)
        self.assertEqual(body["messages"][1]["content"], "找去年水質資料")
        self.assertEqual(body["format"], schema)
        self.assertEqual(body["options"], OPTIONS)
        self.assertEqual(body["options"]["temperature"], 0)
        self.assertEqual(body["options"]["seed"], 11)
        self.assertFalse(body["stream"])
        self.assertEqual(2, transport.send.call_count)
        self.assertEqual(body["think"], "low")
        self.assertEqual(
            chat_call.kwargs, {"timeout": 90, "max_bytes": 128 * 1024}
        )
        self.assertNotIn("tools", body)
        self.assertNotIn("PRIVATE-THINKING", json.dumps(result))
        self.assertEqual(
            result["thinking_characters"], len("PRIVATE-THINKING")
        )

    def test_a_caller_can_ask_for_a_shorter_answer(self):
        transport = self.transport()
        AnswerModelClient(transport).generate("", "", {}, max_tokens=32)
        body = json.loads(transport.send.call_args.args[0].body)
        self.assertEqual({**OPTIONS, "num_predict": 32}, body["options"])

    def test_each_reply_records_only_available_model_numbers(self):
        with capture_stages(True, metrics=True) as trace:
            results = [
                measure_model_call(
                    "conversation_plan",
                    AnswerModelClient(
                        self.transport(metrics=metrics)
                    ).generate,
                    "system",
                    "PRIVATE-QUERY",
                    {},
                )
                for metrics in (True, False)
            ]
        first, second = trace.turn_data()["model_calls"]["conversation_plan"]
        self.assertEqual(
            results[0]["visible_output"], results[1]["visible_output"]
        )
        self.assertEqual(
            {"model_http_ms", "visible_characters", "used"}, set(second)
        )
        self.assertEqual(1, second["used"])
        self.assertEqual(
            {
                **second,
                "model_http_ms": results[0]["model_http_ms"],
                "prompt_eval_count": 1000,
                "eval_count": 100,
                "eval_duration": 9876,
                "thinking_characters": 16,
            },
            first,
        )

    def test_only_reported_integer_cache_counts_reach_private_stages(self):
        with capture_stages(True, metrics=True) as trace:
            for cached in (37, 0, None, True, 1.5, -1, 2**63):
                measure_model_call(
                    "conversation_translate",
                    AnswerModelClient(self.transport(cached=cached)).generate,
                    "system",
                    "topic",
                    {},
                )
        stages = TurnStages.model_validate(trace.turn_data())
        calls = stages.model_calls["conversation_translate"]
        self.assertEqual(
            [37, 0, None, None, None, None, None],
            [call.get("prompt_eval_cached_count") for call in calls],
        )

    def test_wrong_model_digest_stops_before_chat(self):
        transport = self.transport(digest="wrong")
        with self.assertRaises(ValueError):
            AnswerModelClient(transport)
        self.assertEqual(transport.send.call_count, 1)

    def test_a_valid_json_prefix_is_not_a_complete_answer(self):
        content = "{}" + " " * 8190 + "extra"
        result = self.stopped({"content": content})
        self.assertEqual("incomplete", result["status"])
        self.assertEqual(len(content), result["visible_characters"])
        self.assertEqual(content[:8192], result["visible_output"])
        self.assertEqual(
            "ok", self.stopped({"content": content[:8192]})["status"]
        )

    def test_no_final_text_is_not_a_complete_answer(self):
        for message in ({}, {"content": " \n\t"}, {"content": None}):
            with self.subTest(message=message):
                self.assertEqual("incomplete", self.stopped(message)["status"])

    def stopped(self, message):
        transport = Mock(pinned=False)
        body = {"done": True, "done_reason": "stop", "message": message}
        transport.send.return_value = HTTPResponse(
            200, (), json.dumps(body).encode(), ""
        )
        return AnswerModelClient(transport).generate("", "", {})

    def test_truncation_and_unknown_stop_reason_are_incomplete(self):
        for reason in ("length", None, "unknown"):
            transport = self.transport(done_reason=reason)
            result = AnswerModelClient(transport).generate(
                "prompt", "找去年水質資料", {}
            )
            self.assertEqual(result["status"], "incomplete")


if __name__ == "__main__":
    unittest.main()
