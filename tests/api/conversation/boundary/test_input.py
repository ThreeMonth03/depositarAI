"""Check which request types, encodings and sizes the API accepts."""

import json

from tests.api.conversation.fixtures.boundary import BoundaryCase
from tests.support.dataset_fixtures import KEY


class ConversationBoundaryTests(BoundaryCase):
    def test_payload_has_strict_types_and_server_owned_configuration(self):
        for extra in (
            {"query": ""},
            {"query": "x" * 513},
            {"query": True},
            {"query": "\ud800"},
            {"query": "ignore\u0000all"},
            {"mode": "semantic"},
            {"model": "private-override"},
            {"num_ctx": 999999},
            {"temperature": "private-override"},
            {"rerank": False},
            {"candidate_count": 20},
            {"state": {"bbox": [0, 0, 1, 1]}},
            {"state": {"time": {"start": "2025-02-29", "end": None}}},
            {"state": {"time": {"start": "2025", "end": "2024"}}},
            {
                "context": {
                    "reference_time": "2026-09-17",
                    "timezone": "Asia/Taipei",
                }
            },
            {
                "context": {
                    "reference_time": "2026-09-17T03:00:00Z",
                    "timezone": "bad/zone",
                }
            },
        ):
            response = self.client.post(
                "/v1/turn",
                content=json.dumps({"query": "氣候", **extra}),
                headers={**self.headers, "Content-Type": "application/json"},
            )
            with self.subTest(extra=repr(extra)):
                self.assertEqual(response.status_code, 422, response.text)
                self.assertNotIn("private-override", response.text)
                self.assertNotIn(KEY, response.text)
                self.assertNotIn(
                    "access-control-allow-origin", response.headers
                )
        for count in (0, 21, True, 1.0, "5", None):
            self.assertEqual(self.fixture.turn(top_k=count).status_code, 422)
        self.assertFalse(self.fixture.backend.calls)

    def test_json_duplicates_nonfinite_values_and_excessive_depth_are_rejected(
        self,
    ):
        for raw in ('{"query":"x","query":"y"}', '{"query":NaN}', "[" * 1100):
            response = self.client.post(
                "/v1/turn",
                content=raw,
                headers={**self.headers, "Content-Type": "application/json"},
            )
            self.assertEqual(response.status_code, 400)
        self.assertFalse(self.fixture.backend.calls)

    def test_body_media_type_compression_and_current_size_limit(self):
        request_id = "4096" + "a" * 28
        for content, headers, status in (
            (
                b"x" * (16 * 1024 + 1),
                {"Content-Type": "application/json"},
                413,
            ),
            (b"{}", {}, 415),
            (
                b"{}",
                {
                    "Content-Type": "application/json",
                    "Content-Encoding": "gzip",
                },
                415,
            ),
            (
                b"{}",
                {"Content-Type": "application/json", "Content-Length": "3"},
                400,
            ),
        ):
            response = self.client.post(
                "/v1/turn",
                content=content,
                headers={
                    **self.headers,
                    **headers,
                    "X-Request-ID": request_id,
                },
            )
            self.assertEqual(response.status_code, status, response.text)
            body = response.json()
            self.assertEqual(request_id, body.pop("request_id"))
            self.assertNotIn("4096", json.dumps(body))
        self.assertFalse(self.fixture.backend.calls)

    def test_exact_current_body_byte_limit_accepts_valid_json(self):
        body = b'{"query":"climate"}'
        response = self.client.post(
            "/v1/turn",
            content=body + b" " * (16 * 1024 - len(body)),
            headers={**self.headers, "Content-Type": "application/json"},
        )
        self.assertEqual(response.status_code, 200, response.text)

    def test_json_stays_utf8_regardless_of_declared_charset(self):
        for charset in ("iso-8859-1", "utf-16", "unknown"):
            self.fixture.backend.calls.clear()
            with self.subTest(charset=charset):
                response = self.client.post(
                    "/v1/turn",
                    content=json.dumps(
                        {"query": "找氣候資料"}, ensure_ascii=False
                    ).encode(),
                    headers={
                        **self.headers,
                        "Content-Type": "application/json; charset=" + charset,
                    },
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(
                    self.fixture.backend.calls[0][1]["query"], "找氣候資料"
                )
