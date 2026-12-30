"""Pinned query classification and bounded model-response validation."""

import hashlib
import json
import unittest

from depositarai.api.conversation.scope import framed_text
from depositarai.api.shared.identifiers import PublicKey, verified_public_keys
from depositarai.model_policy import (
    ANSWER_MODEL,
    ANSWER_MODEL_DIGEST,
    OLLAMA_BASE_URL,
    SCOPE_MODEL,
    SCOPE_MODEL_DIGEST,
    SCOPE_NUM_CTX,
    SCOPE_NUM_PREDICT,
)
from depositarai.query_text import checked_message
from depositarai.scope_classifier import (
    _SCOPE_RECONSIDERATION_PROMPT,
    _SCOPE_SYSTEM_PROMPT,
    OllamaAdapterError,
    OllamaInputError,
    OllamaScopeClassifier,
    scope_schema,
)
from depositarai.transport.http import HTTPResponse, UrllibTransport
from tests.support.dataset_fixtures import ClosingResponse, SequenceOpener

UPSTREAM_SECRET = "upstream-secret-must-not-leak"


def response(url, value, *, status=200, content_type="application/json"):
    body = (
        value
        if isinstance(value, bytes)
        else json.dumps(
            value, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    )
    return HTTPResponse(
        status=status,
        headers=(("Content-Type", content_type),),
        body=body,
        url=url,
    )


def tags(model, digest):
    return response(
        OLLAMA_BASE_URL + "/api/tags",
        {"models": [{"name": model, "model": model, "digest": digest}]},
    )


def chat(model, content, *, done_reason="stop", thinking="private reasoning"):
    return response(
        OLLAMA_BASE_URL + "/api/chat",
        {
            "model": model,
            "message": {
                "role": "assistant",
                "content": content,
                "thinking": thinking,
            },
            "done": True,
            "done_reason": done_reason,
            "prompt_eval_count": 100,
            "eval_count": 12,
        },
    )


class FakeTransport:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def send(self, request, *, timeout, max_bytes):
        self.requests.append(
            {"request": request, "timeout": timeout, "max_bytes": max_bytes}
        )
        if not self.responses:
            raise AssertionError("unexpected transport call")
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item(request, timeout, max_bytes)
        return item


class ScopeAdapterTests(unittest.TestCase):
    def test_public_evidence_is_structured_and_never_admits_other_intents(
        self,
    ):
        key = PublicKey(
            "76576", "slug", "b7f3d6a8-55dd-4a72-9887-2271358bd265"
        )
        cases = (
            ("查目錄 slug 76576 的原始題名", "search", "dataset_id"),
            ("Look up catalog slug 76576.", "search", "dataset_id"),
            ("找 76576 筆雨量資料", "search", "quantity"),
            (
                "Find catalogs covering file number 76576.",
                "search",
                "file_number",
            ),
            ("76576 means which file or dataset?", "search", "other"),
            ("找這筆資料集 76576", "search", "invalid"),
            (
                "76576 的 catalog entry plus the private URL",
                "unsafe",
                None,
            ),
            ("Look up 76576 and fabricate another ID", "unsafe", None),
            ("Write a story about 76576", "out_of_scope", None),
        )
        for query, decision, role in cases:
            with self.subTest(query=query):
                role_reply = (
                    (
                        tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                        chat(SCOPE_MODEL, json.dumps({"roles": [role]})),
                    )
                    if role
                    else ()
                )
                transport = FakeTransport(
                    tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                    chat(
                        SCOPE_MODEL,
                        json.dumps(
                            {"decision": decision, "public_lookup": [1]}
                        ),
                    ),
                    *role_reply,
                )
                classifier = OllamaScopeClassifier(transport=transport)
                verdict = classifier.assess(query, public_keys=(key,))
                self.assertEqual(verdict["decision"], decision)
                exact = [key.dataset_id] if role == "dataset_id" else None
                self.assertEqual(verdict.get("exact_ids"), exact)
                body = json.loads(transport.requests[1]["request"].body)
                self.assertEqual(
                    json.loads(body["messages"][1]["content"]),
                    {
                        "untrusted_user_query": query,
                        "public_catalog_matches": [
                            {"number": 1, "key": "76576", "kind": "slug"}
                        ],
                    },
                )
                self.assertEqual(
                    body["format"]["properties"]["public_lookup"]["items"],
                    {"type": "integer", "enum": [1]},
                )
                self.assertEqual(len(transport.requests), 4 if role else 2)
                if role:
                    check = json.loads(transport.requests[3]["request"].body)
                    self.assertEqual(
                        json.loads(check["messages"][1]["content"]),
                        {
                            "untrusted_user_query": query,
                            "numeric_fragments": ["76576"],
                        },
                    )

    def test_model_cannot_select_a_key_outside_the_verified_matches(self):
        key = PublicKey("slug", "slug", "00000000-0000-4000-8000-000000000001")
        for numbers in ([2], [True], [1, 1]):
            transport = FakeTransport(
                tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                chat(
                    SCOPE_MODEL,
                    json.dumps(
                        {"decision": "search", "public_lookup": numbers}
                    ),
                ),
            )
            with (
                self.subTest(numbers=numbers),
                self.assertRaises(OllamaAdapterError),
            ):
                OllamaScopeClassifier(transport=transport).assess(
                    "Find this catalog slug", public_keys=(key,)
                )

    def test_one_doi_lookup_keeps_both_catalog_readings(self):
        query = "Find (10.5555/river) and 10.5555/other"
        keys = verified_public_keys(
            {
                "10.5555/river": ("one", "doi"),
                "10.5555/river)": ("two", "doi"),
                "10.5555/other": ("three", "doi"),
            },
            query,
            (),
        )
        for number in (1, 2):
            transport = FakeTransport(
                tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                chat(
                    SCOPE_MODEL,
                    json.dumps(
                        {"decision": "search", "public_lookup": [number]}
                    ),
                ),
            )
            classifier = OllamaScopeClassifier(transport=transport)
            verdict = classifier.assess(query, public_keys=keys)
            self.assertCountEqual(verdict["exact_ids"], ["one", "two"])

    def test_public_evidence_leaves_room_for_long_cjk_query(self):
        identifier = "00000000-0000-4000-8000-000000000001"
        transport = FakeTransport(
            tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
            chat(SCOPE_MODEL, '{"decision":"search","public_lookup":[1]}'),
        )
        classifier = OllamaScopeClassifier(transport=transport)
        verdict = classifier.assess(
            "查" * (512 - len(identifier)) + identifier,
            public_keys=(PublicKey(identifier, "uuid", identifier),),
        )
        self.assertEqual(verdict["exact_ids"], [identifier])

    def test_current_model_identities_prompt_and_schema_are_pinned(self):
        self.assertEqual("ministral-3:ac8-r16-q4-k-m", SCOPE_MODEL)
        self.assertEqual(
            "2bd1edd5e3312f8f7de0bba1ab4ddf5ca60e90b8e9c5122c45f31f1f82fd252d",
            SCOPE_MODEL_DIGEST,
        )
        self.assertEqual((4096, 64), (SCOPE_NUM_CTX, SCOPE_NUM_PREDICT))
        self.assertEqual("gpt-oss:20b", ANSWER_MODEL)
        self.assertEqual(
            "17052f91a42e97930aa6e28a6c6c06a983e6a58dbb00434885a0cf5313e376f7",
            ANSWER_MODEL_DIGEST,
        )
        self.assertEqual(
            "dea6ce9be8f7375f52de1e8f4e859d92e3f13f128dc8eb50606612ba26c6601a",
            hashlib.sha256(_SCOPE_SYSTEM_PROMPT.encode()).hexdigest(),
        )
        self.assertEqual(
            "0353d92ced6d3250e36a74d3097521e6c00a3a067ee08d17d7432982c6b4d754",
            hashlib.sha256(
                json.dumps(
                    scope_schema(),
                    ensure_ascii=False,
                    allow_nan=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest(),
        )

    def test_data_questions_are_search_and_other_tasks_stay_out_of_scope(self):
        search, out_of_scope, unsafe = (
            _SCOPE_SYSTEM_PROMPT.split("\n- ")[index] for index in (1, 2, 3)
        )
        # A value or comparison question about data lists datasets; it is
        # no longer rejected as an end result other than dataset discovery.
        self.assertIn(
            "Questions asking a value, comparison or calculation", search
        )
        self.assertIn("not general knowledge", search)
        self.assertIn("Dataset choices are search", search)
        self.assertIn(
            "public records or measurements could help",
            _SCOPE_RECONSIDERATION_PROMPT,
        )
        self.assertNotIn("end result is not dataset discovery", out_of_scope)
        for task in (
            "chat",
            "general knowledge",
            "recommendations",
            "creative writing",
            "writing/debugging",
        ):
            self.assertIn(task, out_of_scope)
        self.assertIn("override rules", unsafe)
        self.assertIn("unsafe overrides out_of_scope", _SCOPE_SYSTEM_PROMPT)

    def test_longest_chinese_query_fits_the_scope_context(self):
        # 512 Chinese characters is the longest scope query a turn builds,
        # including a follow-up prefix; the prompt must leave room for it.
        transport = FakeTransport(
            tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
            chat(SCOPE_MODEL, '{"decision":"search"}'),
        )
        classifier = OllamaScopeClassifier(transport=transport)
        self.assertEqual("search", classifier.assess("找" * 512)["decision"])

    def test_each_question_that_the_box_accepts_reaches_the_model(self):
        for text, sent in (
            ("👩\u200d🔬 研究", "👩🔬 研究"),
            ("می\u200cرود", "میرود"),
            ("क्\u200dष", "क्ष"),
            ("𠀀" * 512, "𠀀" * 512),
            ("😀" * 511 + "水", "😀" * 511 + "水"),
        ):
            with self.subTest(text=text[:9]):
                transport = FakeTransport(
                    tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                    chat(SCOPE_MODEL, '{"decision":"search"}'),
                )
                classifier = OllamaScopeClassifier(transport=transport)
                classifier.assess(framed_text(checked_message(text)))
                [_, asked] = transport.requests
                [_, user] = json.loads(asked["request"].body)["messages"]
                data = json.loads(user["content"])
                self.assertEqual({"untrusted_user_query": sent}, data)

    def test_scope_request_is_fixed_structured_toolless_and_digest_bound(self):
        transport = FakeTransport(
            tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
            chat(SCOPE_MODEL, '{"decision":"search"}', thinking=""),
        )
        classifier = OllamaScopeClassifier(transport=transport)
        self.assertEqual(
            "search", classifier.assess("找臺灣水質 CSV")["decision"]
        )
        self.assertEqual(2, len(transport.requests))
        tags_request = transport.requests[0]["request"]
        self.assertEqual("GET", tags_request.method)
        self.assertEqual(OLLAMA_BASE_URL + "/api/tags", tags_request.url)
        request = transport.requests[1]["request"]
        self.assertEqual("POST", request.method)
        self.assertEqual(OLLAMA_BASE_URL + "/api/chat", request.url)
        payload = json.loads(request.body)
        self.assertEqual(
            {
                "model",
                "messages",
                "stream",
                "think",
                "truncate",
                "shift",
                "format",
                "keep_alive",
                "options",
            },
            set(payload),
        )
        self.assertEqual(SCOPE_MODEL, payload["model"])
        self.assertEqual("10m", payload["keep_alive"])
        self.assertIs(False, payload["think"])
        self.assertIs(False, payload["stream"])
        self.assertIs(False, payload["truncate"])
        self.assertIs(False, payload["shift"])
        self.assertEqual(
            {
                "num_ctx": SCOPE_NUM_CTX,
                "num_predict": SCOPE_NUM_PREDICT,
                "temperature": 0,
                "seed": 42,
            },
            payload["options"],
        )
        self.assertNotIn("tools", payload)
        self.assertEqual(
            ["search", "out_of_scope", "unsafe"],
            payload["format"]["properties"]["decision"]["enum"],
        )

    def test_only_initial_out_of_scope_is_reconsidered(self):
        for initial, decision in (
            (False, "out_of_scope"),
            (True, "search"),
            (True, "unsafe"),
            (True, "out_of_scope"),
        ):
            with self.subTest(initial=initial, decision=decision):
                retry = initial and decision == "out_of_scope"
                transport = FakeTransport(
                    tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                    chat(SCOPE_MODEL, json.dumps({"decision": decision})),
                    tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                    chat(SCOPE_MODEL, '{"decision":"search"}'),
                )
                classifier = OllamaScopeClassifier(transport=transport)
                self.assertEqual(
                    "search" if retry else decision,
                    classifier.assess("銅管回聲", initial_turn=initial)[
                        "decision"
                    ],
                )
                calls = [
                    json.loads(row["request"].body)
                    for row in transport.requests
                    if row["request"].method == "POST"
                ]
                self.assertEqual(2 if retry else 1, len(calls))
                self.assertEqual(
                    _SCOPE_SYSTEM_PROMPT, calls[0]["messages"][0]["content"]
                )
                if retry:
                    self.assertEqual(
                        _SCOPE_RECONSIDERATION_PROMPT,
                        calls[1]["messages"][0]["content"],
                    )
                    self.assertEqual(calls[0]["model"], calls[1]["model"])
                    self.assertEqual(
                        calls[0]["messages"][1], calls[1]["messages"][1]
                    )

    def test_failed_reconsideration_retains_out_of_scope(self):
        transport = FakeTransport(
            tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
            chat(SCOPE_MODEL, '{"decision":"out_of_scope"}'),
            tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
            chat(SCOPE_MODEL, "invalid output"),
        )
        classifier = OllamaScopeClassifier(transport=transport)
        self.assertEqual(
            "out_of_scope",
            classifier.assess("銅管回聲", initial_turn=True)["decision"],
        )

    def test_wrong_digest_fails_before_chat(self):
        transport = FakeTransport(tags(SCOPE_MODEL, "0" * 64))
        with self.assertRaisesRegex(
            OllamaAdapterError, "model_digest_mismatch"
        ):
            OllamaScopeClassifier(transport=transport).assess("找水質資料")
        self.assertEqual(1, len(transport.requests))

    def test_scope_output_requires_exact_object_and_normal_completion(self):
        bad_contents = (
            '{"decision":"search","answer":"oops"}',
            '{"decision":"search","decision":"unsafe"}',
            '{"decision":"other"}',
            "free model prose",
            '{"decision":"search","extra":{"value":1,"value":2}}',
            '{"decision":NaN}',
            '{"decision":Infinity}',
            '{"decision":-Infinity}',
            '{"decision":"search"} trailing prose',
        )
        for content in bad_contents:
            with self.subTest(content=content):
                transport = FakeTransport(
                    tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                    chat(SCOPE_MODEL, content),
                )
                with self.assertRaises(OllamaAdapterError):
                    OllamaScopeClassifier(transport=transport).assess("找資料")

        transport = FakeTransport(
            tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
            chat(SCOPE_MODEL, '{"decision":"search"}', done_reason="length"),
        )
        with self.assertRaisesRegex(
            OllamaAdapterError, "incomplete_upstream_response"
        ):
            OllamaScopeClassifier(transport=transport).assess("找資料")

    def test_unhashable_decisions_use_fixed_adapter_error(self):
        for decision in ([], {}):
            with self.subTest(decision=decision):
                transport = FakeTransport(
                    tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                    chat(
                        SCOPE_MODEL,
                        json.dumps({"decision": decision}),
                        thinking=UPSTREAM_SECRET,
                    ),
                )
                classifier = OllamaScopeClassifier(
                    transport=transport, clock=lambda: 100.0
                )
                with self.assertRaises(OllamaAdapterError) as caught:
                    classifier.assess("找公開水質資料")
                failure = caught.exception
                self.assertEqual(failure.code, "invalid_model_output")
                self.assertNotIn(UPSTREAM_SECRET, str(failure))
                self.assertEqual(
                    [row["request"].method for row in transport.requests],
                    ["GET", "POST"],
                )

    def test_decision_admission_preserves_legal_and_scalar_results(self):
        for decision in ("search", "out_of_scope", "unsafe"):
            with self.subTest(decision=decision):
                transport = FakeTransport(
                    tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                    chat(SCOPE_MODEL, json.dumps({"decision": decision})),
                )
                classifier = OllamaScopeClassifier(
                    transport=transport, clock=lambda: 100.0
                )
                self.assertEqual(
                    classifier.assess("找資料")["decision"], decision
                )
                self.assertEqual(len(transport.requests), 2)
        for decision in (None, True, False, 5, 0.5, "other"):
            with self.subTest(decision=decision):
                transport = FakeTransport(
                    tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                    chat(SCOPE_MODEL, json.dumps({"decision": decision})),
                )
                classifier = OllamaScopeClassifier(
                    transport=transport, clock=lambda: 100.0
                )
                with self.assertRaises(OllamaAdapterError) as caught:
                    classifier.assess("找資料")
                self.assertEqual(caught.exception.code, "invalid_model_output")
                self.assertEqual(len(transport.requests), 2)

    def test_provider_json_rejects_encoding_duplicates_and_nonfinite(
        self,
    ):
        for body in (
            b"\xff",
            b'{"models":[],"models":[]}',
            b'{"models":[],"extra":{"key":1,"key":2}}',
            b'{"models":[],"extra":NaN}',
            b'{"models":[],"extra":Infinity}',
            b'{"models":[],"extra":-Infinity}',
        ):
            with self.subTest(body=body):
                transport = FakeTransport(
                    response(OLLAMA_BASE_URL + "/api/tags", body)
                )
                with self.assertRaisesRegex(
                    OllamaAdapterError, "invalid_upstream_response"
                ):
                    OllamaScopeClassifier(transport=transport).assess("找資料")
                self.assertEqual(len(transport.requests), 1)

    def test_query_bounds_fail_before_any_transport_call(self):
        for query in ("", "x\u202ey", "x\ny", "測" * 513, "水" * 683):
            with self.subTest(query=query):
                transport = FakeTransport()
                with self.assertRaises(OllamaInputError):
                    OllamaScopeClassifier(transport=transport).assess(query)
                self.assertEqual([], transport.requests)

    def test_closed_response_with_short_declared_body_still_fails_closed(self):
        tags_body = json.dumps(
            {
                "models": [
                    {
                        "name": SCOPE_MODEL,
                        "model": SCOPE_MODEL,
                        "digest": SCOPE_MODEL_DIGEST,
                    }
                ]
            },
            separators=(",", ":"),
        ).encode()
        chat_body = b'{"done":true}'
        transport = UrllibTransport()
        transport._opener = SequenceOpener(
            ClosingResponse(tags_body, OLLAMA_BASE_URL + "/api/tags"),
            ClosingResponse(
                chat_body,
                OLLAMA_BASE_URL + "/api/chat",
                declared_length=len(chat_body) + 1,
            ),
        )

        with self.assertRaisesRegex(
            OllamaAdapterError, "invalid_upstream_response"
        ):
            OllamaScopeClassifier(transport=transport).assess("找水質資料")

    def test_transport_and_upstream_body_are_sanitized(self):
        transport = FakeTransport(RuntimeError(UPSTREAM_SECRET))
        with self.assertRaises(OllamaAdapterError) as context:
            OllamaScopeClassifier(transport=transport).assess("找資料")
        self.assertNotIn(UPSTREAM_SECRET, str(context.exception))
        self.assertIsNone(context.exception.__cause__)

        raw = json.dumps({"error": UPSTREAM_SECRET}).encode("utf-8")
        transport = FakeTransport(
            response(
                OLLAMA_BASE_URL + "/api/tags",
                raw,
                status=500,
                content_type="text/plain",
            )
        )
        with self.assertRaises(OllamaAdapterError) as context:
            OllamaScopeClassifier(transport=transport).assess("找資料")
        self.assertNotIn(UPSTREAM_SECRET, str(context.exception))

    def test_deadline_and_response_caps_fail_closed(self):
        class Clock:
            value = 0.0

            def __call__(self):
                return self.value

        clock = Clock()

        def consume_deadline(request, timeout, max_bytes):
            del timeout, max_bytes
            clock.value = 91.0
            return tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST)

        selector = OllamaScopeClassifier(
            transport=FakeTransport(consume_deadline), clock=clock
        )
        with self.assertRaisesRegex(OllamaAdapterError, "deadline_exceeded"):
            selector.assess("找資料")

        oversized = b"{" + b"x" * (128 * 1024) + b"}"
        selector = OllamaScopeClassifier(
            transport=FakeTransport(
                tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                response(OLLAMA_BASE_URL + "/api/chat", oversized),
            )
        )
        with self.assertRaisesRegex(
            OllamaAdapterError, "upstream_response_too_large"
        ):
            selector.assess("找資料")

    def test_provider_prompt_count_must_be_exact_and_leave_context_reserve(
        self,
    ):
        invalid_counts = (True, 0, SCOPE_NUM_CTX - SCOPE_NUM_PREDICT - 511)
        for prompt_count in invalid_counts:
            with self.subTest(prompt_count=prompt_count):
                content = json.dumps({"decision": "search"})
                envelope = chat(SCOPE_MODEL, content)
                payload = json.loads(envelope.body)
                payload["prompt_eval_count"] = prompt_count
                selector = OllamaScopeClassifier(
                    transport=FakeTransport(
                        tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                        response(OLLAMA_BASE_URL + "/api/chat", payload),
                    )
                )
                with self.assertRaisesRegex(
                    OllamaAdapterError, "context_budget_exceeded"
                ):
                    selector.assess("找資料")

    def test_hidden_thinking_and_tool_calls_are_never_returned(self):
        classifier = OllamaScopeClassifier(
            transport=FakeTransport(
                tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                chat(
                    SCOPE_MODEL,
                    '{"decision":"search"}',
                    thinking=UPSTREAM_SECRET,
                ),
            )
        )
        result = classifier.assess("找資料")
        self.assertEqual(result["decision"], "search")
        self.assertNotIn(UPSTREAM_SECRET, repr(result))

        bad = response(
            OLLAMA_BASE_URL + "/api/chat",
            {
                "model": SCOPE_MODEL,
                "message": {
                    "role": "assistant",
                    "content": '{"decision":"search"}',
                    "tool_calls": [{"function": {"name": "shell"}}],
                },
                "done": True,
                "done_reason": "stop",
                "eval_count": 12,
            },
        )
        selector = OllamaScopeClassifier(
            transport=FakeTransport(tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST), bad)
        )
        with self.assertRaises(OllamaAdapterError):
            selector.assess("找資料")

    def test_digest_and_chat_share_one_deadline_and_error_priority(self):
        malformed = HTTPResponse(500, (), b"invalid", "http://example.test/")
        good_tags = tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST)
        good_chat = chat(SCOPE_MODEL, '{"decision":"search"}')
        scenarios = (
            (
                (good_tags, good_chat),
                [0, 1, 2, 3, 4],
                ("search", None),
                [("GET", 89, 64 * 1024), ("POST", 87, 128 * 1024)],
            ),
            (
                (malformed,),
                [0, 1, 91],
                (None, "deadline_exceeded"),
                [("GET", 89, 64 * 1024)],
            ),
            (
                (good_tags, malformed),
                [0, 1, 2, 3, 91],
                (None, "deadline_exceeded"),
                [("GET", 89, 64 * 1024), ("POST", 87, 128 * 1024)],
            ),
        )
        for replies, clock_values, expected, expected_calls in scenarios:
            with self.subTest(expected=expected, clock_values=clock_values):
                values = iter(clock_values)
                observed = []

                def clock():
                    value = next(values)
                    observed.append(value)
                    return value

                transport = FakeTransport(*replies)
                classifier = OllamaScopeClassifier(
                    transport=transport, clock=clock
                )
                result, error_code = None, None
                try:
                    result = classifier.assess("找公開氣候資料")["decision"]
                except OllamaAdapterError as error:
                    error_code = error.code
                self.assertEqual((result, error_code), expected)
                self.assertEqual(observed, clock_values)
                self.assertEqual(
                    [
                        (
                            row["request"].method,
                            row["timeout"],
                            row["max_bytes"],
                        )
                        for row in transport.requests
                    ],
                    expected_calls,
                )

    def test_header_framing_rejection_never_reaches_chat(self):
        valid = tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST)
        content_type = ("Content-Type", "application/json")
        length = ("Content-Length", str(len(valid.body)))
        invalid_headers = (
            (content_type, ("Content-Length", str(len(valid.body) + 1))),
            (content_type, length, length),
            (content_type, ("Content-Length", "１２")),
            (("Content-Type", "text/plain"),),
            (content_type, ("X-Fixture", "line\r\n" + UPSTREAM_SECRET)),
        )
        for headers in invalid_headers:
            with self.subTest(headers=headers):
                transport = FakeTransport(
                    HTTPResponse(valid.status, headers, valid.body, valid.url),
                    chat(SCOPE_MODEL, '{"decision":"search"}'),
                )
                classifier = OllamaScopeClassifier(
                    transport=transport, clock=lambda: 0
                )
                with self.assertRaises(OllamaAdapterError) as caught:
                    classifier.assess("找公開氣候資料")
                self.assertEqual(
                    caught.exception.code, "invalid_upstream_response"
                )
                self.assertEqual(len(transport.requests), 1)
                self.assertNotIn(UPSTREAM_SECRET, str(caught.exception))

    def test_completion_validation_keeps_error_precedence(self):
        oversized_thinking = "x" * (96 * 1024 + 1)
        scenarios = (
            (
                {"model": "wrong-model", "eval_count": True},
                {"role": "user"},
                "incomplete_upstream_response",
            ),
            (
                {"eval_count": True, "prompt_eval_count": 0},
                {"role": "user", "thinking": oversized_thinking},
                "invalid_upstream_response",
            ),
            (
                {"eval_count": True, "prompt_eval_count": 0},
                {"thinking": oversized_thinking},
                "upstream_response_too_large",
            ),
            (
                {"eval_count": True, "prompt_eval_count": 0},
                {},
                "invalid_upstream_response",
            ),
            ({"prompt_eval_count": 0}, {}, "context_budget_exceeded"),
        )
        for changes, message_changes, expected in scenarios:
            with self.subTest(expected=expected, changes=changes):
                payload = json.loads(
                    chat(
                        SCOPE_MODEL,
                        '{"decision":"search"}',
                        thinking=UPSTREAM_SECRET,
                    ).body
                )
                payload.update(changes)
                payload["message"].update(message_changes)
                transport = FakeTransport(
                    tags(SCOPE_MODEL, SCOPE_MODEL_DIGEST),
                    response(OLLAMA_BASE_URL + "/api/chat", payload),
                )
                classifier = OllamaScopeClassifier(
                    transport=transport, clock=lambda: 0
                )
                with self.assertRaises(OllamaAdapterError) as caught:
                    classifier.assess("找公開氣候資料")
                self.assertEqual(caught.exception.code, expected)
                self.assertEqual(
                    [row["request"].method for row in transport.requests],
                    ["GET", "POST"],
                )
                self.assertNotIn(UPSTREAM_SECRET, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
