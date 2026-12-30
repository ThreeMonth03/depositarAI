"""Check how the request command selects and redacts log entries."""

import io
import json
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from depositarai.api.conversation.engine import _QUEUE_CAUSES
from depositarai.api.conversation.planning import PlannerRetry
from depositarai.api.shared.backend_contract import BackendTimeout
from depositarai.operations import cli
from depositarai.operations.deployment import request
from depositarai.operations.shared.paths import repository_root
from depositarai.query_text import message_refusal

ROOT = repository_root()
LAUNCHER = ROOT / "scripts/depositarai.py"


def test_request_skips_a_cut_line_without_joining_the_next_record():
    key = "a" * 32
    first = json.dumps({"request_id": key, "event": "turn"}).encode()
    last = json.dumps({"request_id": key, "event": "request"}).encode()
    cut = first[:-1]
    for tail, expected in (
        (cut, ["turn"]),
        (cut + last + b"\n" + first, ["turn", "turn"]),
    ):
        stream = io.BytesIO(first + b"\n" + tail)
        report = request._read(key, (("", line) for line in stream))
        assert [row["event"] for row in report["events"]] == expected


def test_request_reads_the_selected_api_and_reports_missing_logs(capsys):
    key = "a" * 32
    selector = {
        "app.kubernetes.io/name": "depositarai",
        "app.kubernetes.io/component": "conversation-api",
        "depositarai-catalog-slot": "b" * 16,
    }

    def pod(name, component, slot):
        labels = {
            **selector,
            "app.kubernetes.io/component": component,
            "depositarai-catalog-slot": slot,
        }
        return {"metadata": {"name": name, "labels": labels}, "status": {}}

    def run(args, **kwargs):
        assert args[:3] == ["kubectl", "--namespace", "library"]
        if args[3:5] == ["get", "service"]:
            data = {"spec": {"selector": selector}}
        elif args[3:5] == ["get", "pods"]:
            data = {
                "items": [
                    pod("old", "conversation-api", "seed"),
                    pod("new", "conversation-api", "b" * 16),
                    pod("web", "web", "seed"),
                ]
            }
        else:
            assert args[3] == "logs"
            assert "--since-time=2027-01-20T08:00:00Z" in args
            if "pod/web" in args:
                raise subprocess.CalledProcessError(1, args, stderr=b"private")
            assert "pod/new" in args
            data = {
                "request_id": key,
                "event": "turn",
                "source": "api",
                "status": "degraded",
                "has_search": True,
                "question_raw": "private",
            }
        return Mock(stdout=json.dumps(data).encode())

    with patch("subprocess.run", run):
        code = cli.main(
            [
                "request",
                key[:12],
                "--namespace",
                "library",
                "--since-time",
                "2027-01-20T08:00:00Z",
            ]
        )
    result = capsys.readouterr()
    assert code != 0
    assert "private" not in result.out + result.err
    assert "web" in result.err and "public-edge" in result.err
    (event,) = json.loads(result.out)["events"]
    assert event["job"] == "conversation-api"
    assert event["has_search"] is True


class CLIStartupTests(unittest.TestCase):
    def test_request_reads_pod_files_with_split_records(self):
        key = "a" * 32
        stamp = "2026-12-26T00:00:00Z"
        lines = (
            f'{stamp} stdout P {{"request_id":"{key}",\n'
            f'{stamp} stderr F {{"request_id":"{key}","event":"first"}}\n'
            f'{stamp} stdout F "event":"second"}}\n'
        )
        result = subprocess.run(
            [sys.executable, "-I", "-B", LAUNCHER, "request", key],
            input=lines,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            json.loads(result.stdout)["events"],
            [{"event": "first"}, {"event": "second"}],
        )

    def test_request_finds_the_same_id_without_printing_question_text(self):
        prefix = "0123456789ab"
        full = prefix + "c" * 20
        rows = [
            {
                "request_id": full,
                "event": "request",
                "status": 503,
                "upstream_request_id": "e" * 32,
                "pod": "private",
                "duration_ms": 123.4,
            },
            {
                "request_id": full,
                "event": "turn",
                "source": "api",
                "question_analysis": "private",
                "input_kind": "text",
                "scope_verdict": "out_of_scope",
                "second_opinion": "data",
                "scope_override": False,
                "plan_action": "new_search",
                "has_search": False,
                "status": "unavailable",
                "timing_ms": {
                    "queue": 1.5,
                    "private text": 2,
                    "search": "private",
                    "total": True,
                },
                "model_calls": {
                    "planner": {
                        "attempts": 2,
                        "queue_ms": 0,
                        "service_ms": 42.5,
                        "note": "private",
                    },
                    "private role": {"attempts": 1},
                    "other": {"service_ms": {"note": "private"}},
                },
            },
            {
                "request_id": full,
                "event": "conversation_failed",
                "stage": "eligibility_unavailable",
                "reason": "please find my records",
                "cause": "請幫我找這些資料。",
                "step": "lookup.v2-1",
                "kind": "private Text",
            },
            {"request_id": "e" * 32, "event": "request", "status": 200},
        ]
        for key in (prefix, full):
            lines = "plain text\n" + "\n".join(map(json.dumps, rows))
            result = subprocess.run(
                [sys.executable, "-I", "-B", LAUNCHER, "request", key],
                input=lines,
                text=True,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0)
            self.assertNotIn("private", result.stdout)
            found = json.loads(result.stdout)
            self.assertEqual(found["request_id"], full)
            self.assertEqual(
                found["events"],
                [
                    {
                        "event": "request",
                        "status": 503,
                        "upstream_request_id": "e" * 32,
                        "duration_ms": 123.4,
                    },
                    {
                        "event": "turn",
                        "source": "api",
                        "status": "unavailable",
                        "input_kind": "text",
                        "scope_verdict": "out_of_scope",
                        "second_opinion": "data",
                        "scope_override": False,
                        "plan_action": "new_search",
                        "has_search": False,
                        "timing_ms": {"queue": 1.5},
                        "model_calls": {
                            "planner": {
                                "attempts": 2,
                                "queue_ms": 0,
                                "service_ms": 42.5,
                            }
                        },
                    },
                    {
                        "event": "conversation_failed",
                        "stage": "eligibility_unavailable",
                        "reason": "hidden, see the log",
                        "cause": "hidden, see the log",
                        "step": "lookup.v2-1",
                        "kind": "hidden, see the log",
                    },
                ],
            )
        missing = subprocess.run(
            [sys.executable, "-I", "-B", LAUNCHER, "request", "d" * 12],
            input=lines,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(missing.returncode, 2)
        self.assertEqual(json.loads(missing.stdout), {"status": "unknown"})
        rows.append({"request_id": prefix + "a" * 20, "event": "request"})
        result = subprocess.run(
            [sys.executable, "-I", "-B", LAUNCHER, "request", prefix],
            input="\n".join(map(json.dumps, rows)),
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout), {"status": "ambiguous"})

    def read_event(self, **fields: object):
        output = subprocess.check_output(
            [sys.executable, "-I", "-B", LAUNCHER, "request", "a" * 32],
            input=json.dumps({"request_id": "a" * 32, **fields}),
            text=True,
            timeout=10,
        )
        [event] = json.loads(output)["events"]
        return event

    def test_request_shows_each_reason_that_the_program_writes(self):
        reasons = {*_QUEUE_CAUSES, *PlannerRetry, "unusable count"} | {
            message_refusal({"query": text})
            for text in ("雨" * 513, "???", "雨\u202e量")
        }
        self.assertEqual(request._REASONS, reasons)
        for field, value in (
            *(("cause", str(reason)) for reason in reasons),
            ("cause", BackendTimeout.__name__),
            ("kind", TimeoutError.__name__),
            ("exception", ValueError.__name__),
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    {field: value}, self.read_event(**{field: value})
                )
        self.assertEqual(
            {"reason": "hidden, see the log"}, self.read_event(reason="Smith")
        )

    def test_request_describes_an_empty_list_without_its_filters(self):
        turn = {
            "has_search": True,
            "dataset_ids": [],
            "relevant_count": 0,
            "applied_conditions": {
                "time": {"start": "private", "end": None},
                "place": None,
                "publisher": {"include": ["private"]},
            },
            "planner_retry_reason": "topic from elsewhere",
        }
        self.assertEqual(
            {
                "has_search": True,
                "applied_conditions": ["time", "publisher"],
                "dataset_count": 0,
                "relevant_count": 0,
                "planner_retry_reason": "topic from elsewhere",
            },
            self.read_event(**turn),
        )
        self.assertNotIn(
            "dataset_count", self.read_event(**(turn | {"has_search": False}))
        )
        failed = ["rerank_unavailable", "Private words", ["nested"]]
        self.assertEqual(
            {"warnings": ["rerank_unavailable", "hidden, see the log"]},
            self.read_event(warnings=failed),
        )
        self.assertEqual({}, self.read_event(warnings=[]))
        summary = {"outcome": "none", "sentence_counts": {"number": 2}}
        self.assertEqual(summary, self.read_event(**summary))
