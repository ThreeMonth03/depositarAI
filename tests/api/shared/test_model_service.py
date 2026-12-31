"""Ask a stand-in for a service in the OpenAI format, over real HTTP."""

import asyncio
import json
import logging
import os
import tempfile
import threading
import time
import traceback
import unittest
from collections import deque
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest.mock import patch

from depositarai.api.conversation.catalog_answers import Selection
from depositarai.api.conversation.conversation_backend import (
    ConversationBackend,
)
from depositarai.api.conversation.file_quotes import Choice
from depositarai.api.conversation.overview import ask as overview
from depositarai.api.conversation.second_opinion import Opinion
from depositarai.api.conversation.site_section import Reply
from depositarai.api.conversation.translation import ENGLISH_SCHEMA, SCHEMA
from depositarai.api.conversation.turn.ask import planner_request
from depositarai.api.conversation.wire.public_replies import (
    MESSAGES,
    UNAVAILABLE,
)
from depositarai.api.conversation.wire.types import SearchState
from depositarai.api.shared import model_service, setup_errors
from depositarai.api.shared.backend import BackendFailure
from depositarai.api.shared.model_service import ModelService
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.model_policy import (
    ANSWER_MODEL,
    ANSWER_MODEL_DIGEST,
    MAX_REQUEST_BYTES,
    OLLAMA_BASE_URL,
)
from depositarai.ollama import AnswerModelClient
from depositarai.scope_classifier import scope_schema
from depositarai.transport.http import HTTPRequest, HTTPResponse
from tests.support.conversation_http import ConversationHTTPCase
from tests.support.dataset_fixtures import ConversationFixture
from tests.support.loopback import serve_loopback
from tests.support.private_files import private_text

SECRET = "planted-planted"
# Seconds. A busy machine needs a part of them to reach the stand-in.
SHORT = 2
MODEL = "vendor/some-model"
PLAN = {"kind": "new_search", "roles": {}, "topic": "氣候"}
LOGGER = "depositarai.api.shared.setup_errors"


class PauseTests(unittest.TestCase):
    def test_a_chat_request_without_a_body_is_rejected_before_sending(self):
        settings = {
            "SEARCH_API_ANSWER_API": "openai",
            "SEARCH_API_ANSWER_ADDRESS": "https://example.test/v1",
            "SEARCH_API_ANSWER_MODEL": "test",
        }
        with (
            patch.dict(os.environ, settings, clear=True),
            patch.object(model_service, "read_key", return_value=""),
        ):
            transport = ModelTransport("answer")
        request = HTTPRequest("POST", OLLAMA_BASE_URL + "/api/chat", ())
        with self.assertRaisesRegex(ValueError, "unapproved model operation"):
            transport.send(request, timeout=SHORT, max_bytes=1024)

    def test_a_late_refusal_cannot_shorten_an_existing_pause(self):
        service = ModelService("https://models.example/v1", MODEL)
        with (
            patch.dict(model_service._pauses, clear=True),
            patch.object(model_service, "time") as clock,
        ):
            clock.monotonic.return_value = 1000
            for delay in ("7200", "5"):
                headers = (("Retry-After", delay),)
                refused = HTTPResponse(429, headers, b"", service.address)
                service.note_pause(refused)
            clock.monotonic.return_value = 1006
            with self.assertRaises(setup_errors.SetupError):
                service.check_pause()
            ModelService(service.address, "other").check_pause()
            clock.monotonic.return_value = 4599
            with self.assertRaises(setup_errors.SetupError):
                service.check_pause()
            clock.monotonic.return_value = 4600
            service.check_pause()

    def test_a_date_to_retry_after_counts_from_the_clock_of_the_service(self):
        service = ModelService("https://models.example/v1", MODEL)
        headers = (
            ("Retry-After", "Thu, 01 Jan 1970 00:02:00 GMT"),
            ("Date", "Thu, 01 Jan 1970 00:01:15 GMT"),
        )
        epoch = (headers[0], ("Date", "Thu, 01 Jan 1970 00:00:00 GMT"))
        for sent, wait in ((headers, 45), (headers[:1], 30), (epoch, 120)):
            with self.subTest(sent=sent):
                self.check_pause(service, sent, wait)

    def check_pause(self, service, headers, wait):
        refusal = HTTPResponse(429, headers, b"", service.address)
        with (
            patch.dict(model_service._pauses, clear=True),
            patch.object(model_service, "time") as clock,
        ):
            clock.time.return_value = 90.5
            clock.monotonic.return_value = 1000
            service.note_pause(refusal)
            clock.monotonic.return_value = 999.5 + wait
            with self.assertRaises(setup_errors.SetupError):
                service.request({"messages": [], "format": {}})
            clock.monotonic.return_value = 1000 + wait
            service.check_pause()


@dataclass
class Answer:
    status: int = 200
    body: bytes = b"{}"
    headers: dict[str, str] = field(default_factory=dict)


def completion(content, finish_reason="stop", choices=1, **message):
    choice = {
        "index": 0,
        "message": {"role": "assistant", "content": content, **message},
        "finish_reason": finish_reason,
    }
    usage = {"prompt_tokens": 900, "completion_tokens": 700}
    # The name of a version, as some services reply.
    value = {
        "model": f"{MODEL}-2026-12",
        "choices": [choice] * choices,
        "usage": usage,
    }
    return Answer(body=json.dumps(value).encode())


def refusal(status, **headers):
    """A service may repeat the key that it refuses."""
    message = f"Incorrect API key provided: {SECRET}"
    body = json.dumps({"error": {"message": message}}).encode()
    return Answer(status, body, headers)


def planned(plan=PLAN):
    return completion(json.dumps({"reply": plan}, ensure_ascii=False))


def handler_for(service):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.answer(None)

        def do_POST(self):
            length = int(self.headers["Content-Length"])
            self.answer(json.loads(self.rfile.read(length)))

        def answer(self, body):
            service.requests.append((self.path, self.headers, body))
            reply = service.reply_to(body)
            if reply is None:
                service.released.wait(5)
                return
            self.send_response(reply.status)
            self.send_header("Content-Type", "application/json")
            for name, value in reply.headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(reply.body)

        def log_message(self, *_args):
            pass

    return Handler


class Service:
    """Give the next answer to each request. None never answers."""

    def __init__(self, case):
        self.requests = []
        self.answers = deque()
        self.released = threading.Event()
        server, cleanup = serve_loopback(handler_for(self))
        case.addCleanup(cleanup)
        case.addCleanup(self.released.set)
        self.address = f"http://127.0.0.1:{server.server_port}"

    def reply_to(self, _body):
        return self.answers.popleft()

    def settings(self, role, **settings):
        chosen = {
            "API": "openai",
            "ADDRESS": self.address + "/v1",
            "MODEL": MODEL,
            **settings,
        }
        prefix = f"SEARCH_API_{role.upper()}_"
        return {prefix + name: value for name, value in chosen.items()}


class ServiceCase(unittest.TestCase):
    stand_in = Service

    def setUp(self):
        super().setUp()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.keys = Path(temporary.name)
        for role in ("scope", "answer"):
            private_text(self.keys / f"{role}_model_key", SECRET + "\n")
        self.enterContext(patch.object(model_service, "KEYS", self.keys))
        self.enterContext(
            patch(
                "depositarai.api.backend_operations.public_keys",
                return_value={},
            )
        )
        self.enterContext(patch.dict(setup_errors._reasons, clear=True))
        self.enterContext(patch.dict(model_service._pauses, clear=True))
        self.service = self.stand_in(self)
        self.enterContext(
            patch.dict(
                os.environ,
                self.service.settings("scope")
                | self.service.settings("answer"),
            )
        )

    def answers(self, *answers):
        model_service._pauses.clear()
        self.service.requests.clear()
        self.service.answers.clear()
        self.service.answers.extend(answers)


def backend(**slots):
    return ConversationBackend(
        settings=object(), **{"scope_slots": 1, "answer_slots": 1, **slots}
    )


def call(operation, timeout=5, calls=None):
    question = planner_request("找氣候資料", SearchState(), (), {})
    payloads = {
        "conversation_plan": question.model_dump(),
        "scope": {"query": "找氣候資料"},
        "conversation_catalog_answer": {"resources": [{"name": "a.csv"}]},
    }
    return asyncio.run(
        (calls or backend()).call(operation, payloads[operation], timeout)
    )


class ServiceCallTests(ServiceCase):
    def test_both_calls_speak_the_openai_format(self):
        verdict = {"decision": "search"}
        self.answers(planned(), completion(json.dumps(verdict)))
        settings = {
            "SEARCH_API_ANSWER_EFFORT": "low",
            "SEARCH_API_ANSWER_ADDRESS": self.service.address + "/v1/",
        }
        with patch.dict(os.environ, settings), self.assertNoLogs(level="INFO"):
            reply = call("conversation_plan")["reply"]
            self.assertEqual(verdict, call("scope"))
        self.assertEqual(PLAN, json.loads(reply))
        for (path, headers, body), efforts in zip(
            self.service.requests,
            ({"reasoning_effort": "low"}, {}),
            strict=True,
        ):
            self.assertEqual("/v1/chat/completions", path)
            self.assertEqual(f"Bearer {SECRET}", headers["Authorization"])
            # The page "Data and privacy" says that a service learns neither
            # the address nor the browser of a visitor.
            self.assertEqual("depositarAI", headers["User-Agent"])
            sent = {name.lower() for name in headers}
            transport = {"accept", "accept-encoding", "connection", "host"}
            content = {"authorization", "content-length", "content-type"}
            self.assertLessEqual(sent, {"user-agent"} | transport | content)
            roles = [message["role"] for message in body.pop("messages")]
            self.assertEqual(["system", "user"], roles)
            form = body.pop("response_format")
            self.assertEqual("json_schema", form["type"])
            self.assertIs(True, form["json_schema"]["strict"])
            self.assertEqual(
                {
                    "model": MODEL,
                    "max_completion_tokens": 4096,
                    "temperature": 0,
                    **efforts,
                },
                body,
            )

    def test_a_service_can_use_its_own_temperature(self):
        self.answers(planned())
        with patch.dict(os.environ, SEARCH_API_ANSWER_TEMPERATURE="none"):
            call("conversation_plan")
        self.assertNotIn("temperature", self.service.requests[0][2])

    def test_a_local_service_needs_no_key(self):
        (self.keys / "answer_model_key").unlink()
        self.answers(planned())
        call("conversation_plan")
        self.assertNotIn("Authorization", self.service.requests[0][1])

    def test_a_question_that_is_too_long_is_never_sent(self):
        asked = {
            "messages": [{"role": "user", "content": "x" * MAX_REQUEST_BYTES}],
            "format": {},
        }
        with self.assertRaisesRegex(
            ValueError, "^invalid model request size$"
        ):
            ModelService.from_environment("answer").request(asked)

    def test_a_failure_is_asked_once_and_logged_without_the_key(self):
        failures = (
            (
                refusal(400),
                "refused the model or the form of the request (HTTP 400)",
            ),
            (refusal(401), "refused the key (HTTP 401)"),
            (
                refusal(429, Retry_After="17"),
                "has no quota left (HTTP 429) and says to wait 17 s",
            ),
            (refusal(429), "has no quota left (HTTP 429)"),
            (
                refusal(429, Retry_After=f"soon {SECRET}"),
                "has no quota left (HTTP 429)",
            ),
            (refusal(500), "failed (HTTP 500)"),
            (
                Answer(body=SECRET.encode()),
                "doesn't reply in the OpenAI format",
            ),
            (
                Answer(body=b'{"choices":[]}'),
                "doesn't reply in the OpenAI format",
            ),
            (completion([SECRET]), "doesn't reply in the OpenAI format"),
            (
                completion('{"decision":"search"}', choices=2),
                "doesn't reply in the OpenAI format",
            ),
            (
                completion('{"decision":"search"}', refusal=SECRET),
                "says that the model refused to answer",
            ),
        )
        for operation, part in (
            ("conversation_plan", "answer model"),
            ("scope", "scope model"),
        ):
            for answer, reason in failures:
                with self.subTest(operation=operation, reason=reason):
                    setup_errors._reasons.clear()
                    self.answers(answer)
                    with (
                        self.assertLogs(level=logging.DEBUG) as logs,
                        self.assertRaises(BackendFailure) as caught,
                    ):
                        call(operation)
                    self.assertEqual(1, len(self.service.requests))
                    self.assertIn(
                        f"WARNING:{LOGGER}:{part}: the service {reason}",
                        logs.output,
                    )
                    self.assert_no_key(caught.exception, logs)

    def test_nobody_asks_before_the_service_says_so(self):
        """Some services also count the requests that they refuse."""
        for wait, pause in (("60", 60), ("86400", 3600)):
            self.answers(refusal(429, Retry_After=wait), planned())
            with patch.object(model_service, "time") as clock:
                for now in (1000, 1000 + pause - 1):
                    clock.monotonic.return_value = now
                    with self.assertRaises(BackendFailure):
                        call("conversation_plan")
                self.assertEqual(1, len(self.service.requests))
                clock.monotonic.return_value = 1000 + pause
                self.assertIn("reply", call("conversation_plan"))

    def test_a_call_that_waited_for_its_turn_sees_the_pause(self):
        """Both calls start before the service says to wait."""
        calls = backend(turn_slots=2)
        line = calls.model_slots._slots["answer"]
        queued, escaped = threading.Event(), threading.Event()

        def refuse(_body):
            if not queued.wait(5):
                escaped.set()
            return refusal(429, Retry_After="60")

        async def both():
            one = (call, "conversation_plan", 5, calls)
            results = asyncio.gather(
                asyncio.to_thread(*one),
                asyncio.to_thread(*one),
                return_exceptions=True,
            )
            try:
                while not line._waiting() and not results.done():
                    await asyncio.sleep(0.01)
                self.assertTrue(line._waiting())
            finally:
                queued.set()
            return await results

        def slowly(*pause):
            time.sleep(0.1)
            note(*pause)

        note = model_service._pause
        with (
            patch.object(self.service, "reply_to", refuse),
            patch.object(model_service, "_pause", slowly),
        ):
            failures = asyncio.run(both())
        self.assertFalse(escaped.is_set())
        self.assertEqual(
            [BackendFailure] * 2, [type(failure) for failure in failures]
        )
        self.assertEqual(1, len(self.service.requests))

    def assert_no_key(self, error, logs):
        lines = list(logs.output)
        while error is not None:
            lines += traceback.format_exception(error, chain=False)
            lines.append(repr(error))
            error = error.__context__
        self.assertNotIn(SECRET, "\n".join(lines))

    def test_a_slow_service_ends_at_the_deadline_and_frees_its_slot(self):
        """A model of our own would go on and keep the slot for minutes."""
        calls = backend(turn_slots=2)
        for operation, answer in (
            ("conversation_plan", planned()),
            ("scope", completion('{"decision":"search"}')),
        ):
            with self.subTest(operation=operation):
                self.answers(None, answer)
                with self.assertRaises(BackendFailure):
                    call(operation, SHORT, calls)
                self.assertEqual(1, len(self.service.requests))
                self.assertTrue(call(operation, 5, calls))

    def test_a_reply_cut_by_its_limit_is_not_used(self):
        verdict = '{"decision":"search"}'
        for content in (verdict, "", None):
            self.answers(completion(content, "length"))
            with self.assertRaises(BackendFailure):
                call("scope")
            self.answers(completion(content, "length"))
            self.assertEqual(
                {"error": "planner_incomplete"}, call("conversation_plan")
            )

    def test_a_choice_that_leaves_out_the_entries_keeps_its_files(self):
        operation = "conversation_catalog_answer"
        choice = {
            "citations": [{"resource": 1, "fields": ["size"]}],
            "order": "as_selected",
            "status": "answer",
        }
        self.answers(completion(json.dumps(choice)))
        self.assertEqual({"dataset": [], **choice}, call(operation))
        # Every other fault still discards the whole choice.
        del choice["order"]
        for text in (json.dumps(choice), "[]", "No."):
            self.answers(completion(text))
            self.assertEqual({}, call(operation))

    def test_a_refusal_in_words_is_not_a_reply(self):
        self.answers(completion("No."))
        with self.assertRaises(BackendFailure):
            call("scope")


class OneRealModel(ConversationFixture):
    """Only one operation asks the stand-in, all others have an answer."""

    def __init__(self, operation):
        super().__init__()
        self.operation = operation
        self.models = backend()

    async def call(self, operation, payload, timeout):
        if operation != self.operation:
            return await super().call(operation, payload, timeout)
        return await self.models.call(operation, payload, min(timeout, SHORT))


class ServersTests(ServiceCase):
    """Two roles, and the server or servers where their models answer."""

    def ask_both(self, calls):
        async def both():
            return await asyncio.gather(
                asyncio.to_thread(call, "scope", 5, calls),
                asyncio.to_thread(call, "conversation_plan", 5, calls),
            )

        verdict, plan = asyncio.run(both())
        self.assertEqual({"decision": "search"}, verdict)
        self.assertEqual(PLAN, json.loads(plan["reply"]))

    def reply(self, body):
        if "decision" in json.dumps(body["response_format"]):
            return completion('{"decision":"search"}')
        return planned()

    def test_two_roles_on_one_server_take_turns(self):
        calls = backend()
        line = calls.model_slots._slots["answer"]
        seen = []

        def reply_to(body):
            until = time.monotonic() + 5
            while not (seen or line._waiting()) and time.monotonic() < until:
                time.sleep(0.01)
            seen.append((len(self.service.requests), bool(line._waiting())))
            return self.reply(body)

        with patch.object(self.service, "reply_to", reply_to):
            self.ask_both(calls)
        # The second one waits while the first is with the server.
        self.assertEqual([(1, True), (2, False)], seen)

    def test_two_servers_work_at_the_same_time(self):
        other = Service(self)
        together = threading.Barrier(2)

        def reply_to(body):
            together.wait(5)
            return self.reply(body)

        with (
            patch.dict(os.environ, other.settings("scope")),
            patch.object(self.service, "reply_to", reply_to),
            patch.object(other, "reply_to", reply_to),
        ):
            self.ask_both(backend())

    def test_the_summary_can_have_a_service_with_its_own_key(self):
        other = Service(self)
        other.answers.extend([completion("{}"), refusal(401)])
        key = self.keys / "summary_model_key"
        key.write_text("another-key\n")
        key.chmod(0o600)
        settings = other.settings("summary", MODEL="a-large-model")
        with patch.dict(os.environ, settings):
            planner = AnswerModelClient(
                ModelTransport("summary", keep_alive=-1)
            )
            planner.generate("", "", {})
            with (
                self.assertLogs(LOGGER) as logs,
                self.assertRaises(setup_errors.SetupError),
            ):
                planner.generate("", "", {})
        self.assertEqual([], self.service.requests)
        _path, headers, body = other.requests[0]
        self.assertEqual("Bearer another-key", headers["Authorization"])
        self.assertEqual("a-large-model", body["model"])
        self.assertIn("summary model: the service refused", logs.output[0])


class SiteMessageTests(ServiceCase, ConversationHTTPCase):
    def test_each_failure_ends_in_a_message_that_the_site_has(self):
        """One request reaches the service, so nothing uses up its quota."""
        for operation, status, message in (
            ("conversation_plan", "degraded", MESSAGES["plan_unavailable"]),
            ("scope", "unavailable", UNAVAILABLE),
        ):
            for answer in (
                refusal(401),
                refusal(429, Retry_After="17"),
                refusal(429),
                Answer(body=b"<html>"),
                completion('{"decision":"search"}', refusal="No."),
                None,
            ):
                with self.subTest(operation=operation, answer=answer):
                    self.answers(answer)
                    with self.assertLogs(level="WARNING"):
                        result = self.run_turn(
                            OneRealModel(operation), query="找氣候資料"
                        )
                    self.assertEqual(status, result.status)
                    self.assertEqual(message, result.message)
                    self.assertEqual(1, len(self.service.requests))

    def test_an_unreadable_plan_is_asked_for_at_most_twice(self):
        """The second question differs. Our own model gets it as well."""
        cut = completion('{"reply":{"kind"', "length")
        for first, second, status in (
            (cut, planned(), "ok"),
            (completion("Sorry"), completion("Sorry"), "degraded"),
            (planned(PLAN | {"topic": "氣" * 300}), planned(), "ok"),
            (planned(PLAN | {"topic": ""}), planned({}), "degraded"),
        ):
            self.answers(first, second)
            result = self.run_turn(
                OneRealModel("conversation_plan"), query="找氣候資料"
            )
            self.assertEqual(status, result.status)
            self.assertEqual(2, len(self.service.requests))


class SettingTests(ServiceCase):
    def test_a_wrong_setting_is_named_without_its_value(self):
        for name, value in (
            ("API", "azure"),
            ("API", "ollama"),
            ("ADDRESS", ""),
            ("ADDRESS", "ftp://models.test/v1"),
            ("ADDRESS", f"https://user:{SECRET}@models.test/v1"),
            ("ADDRESS", f"https://models.test/v1?key={SECRET}"),
            ("MODEL", ""),
            ("MODEL", "two words"),
            ("EFFORT", "a lot"),
            ("EFFORT", "low\n"),
            ("TEMPERATURE", "0.5"),
        ):
            variable = f"SEARCH_API_ANSWER_{name}"
            with (
                self.subTest(name=name, value=value),
                patch.dict(os.environ, {variable: value}),
                self.assertRaisesRegex(
                    setup_errors.SetupError, "^SEARCH_API_ANSWER_"
                ) as caught,
            ):
                ModelTransport("answer")
            self.assertNotIn(SECRET, str(caught.exception))

    def test_a_key_that_no_header_can_hold_is_named_by_its_file(self):
        for key in (b"", b"two words", SECRET.encode() + b"\nX: y", b"\xff\n"):
            (self.keys / "answer_model_key").write_bytes(key)
            with self.assertRaisesRegex(
                setup_errors.SetupError,
                "^answer_model_key: expected one line of ASCII without ",
            ):
                ModelTransport("answer")

    def test_neither_a_service_nor_its_request_shows_the_key(self):
        service = ModelService.from_environment("answer")
        asked = {"model": "x", "messages": [], "format": {}}
        self.assertEqual(SECRET, service.key)
        self.assertNotIn(SECRET, repr(service) + repr(service.request(asked)))

    def test_our_own_model_can_answer_at_another_address(self):
        models = [{"name": ANSWER_MODEL, "digest": ANSWER_MODEL_DIGEST}]
        self.answers(Answer(body=json.dumps({"models": models}).encode()))
        settings = {
            "SEARCH_API_ANSWER_API": "ollama",
            "SEARCH_API_ANSWER_ADDRESS": self.service.address,
            "SEARCH_API_ANSWER_MODEL": "",
        }
        with patch.dict(os.environ, settings):
            AnswerModelClient(ModelTransport("answer"))
        ((path, headers, _),) = self.service.requests
        self.assertEqual("/api/tags", path)
        self.assertNotIn("Authorization", headers)


class StrictFormTests(ServiceCase):
    """OpenAI and Groq refuse a schema that breaks one of these rules."""

    def schemas(self):
        for shown in ({}, {1: "雨量"}):
            question = planner_request("找 CSV", SearchState(), (), shown)
            yield question.reply_schema
        yield from (SCHEMA, ENGLISH_SCHEMA, overview.schema(3))
        yield Opinion.model_json_schema()
        yield Reply.model_json_schema()
        yield Selection.model_json_schema()
        yield Choice.model_json_schema()
        yield scope_schema()

    def objects(self, node):
        if isinstance(node, list):
            for item in node:
                yield from self.objects(item)
        elif isinstance(node, dict):
            if node.get("type") == "object":
                yield node
            yield from self.objects(list(node.values()))

    def test_every_schema_is_a_closed_object_with_only_required_fields(self):
        service = ModelService.from_environment("answer")
        for schema in self.schemas():
            asked = {"messages": [], "format": schema}
            body = json.loads(service.request(asked).body)
            sent = body["response_format"]["json_schema"]["schema"]
            with self.subTest(schema=sent):
                self.assertEqual("object", sent["type"])
                for node in self.objects(sent):
                    self.assertIs(False, node["additionalProperties"])
                    self.assertEqual(
                        set(node["properties"]), set(node["required"])
                    )


if __name__ == "__main__":
    unittest.main()
