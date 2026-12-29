"""Check body replay and the response headers enforced at the boundary."""

from depositarai.api.shared.middleware import BoundaryMiddleware
from tests.api.conversation.fixtures.boundary import ASGICase


class ConversationASGITests(ASGICase):
    async def test_boundary_replays_once_and_replaces_response_headers(self):
        received, sent = [], []
        incoming = iter(
            [
                {"type": "http.request", "body": self.body},
                {"type": "http.disconnect"},
            ]
        )

        async def receive():
            return next(incoming)

        async def downstream(scope, replay, send):
            received.extend([await replay(), await replay()])
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [
                        (b"X-Request-ID", b"untrusted"),
                        (b"cache-control", b"public"),
                        (b"X-Content-Type-Options", b"unsafe"),
                        (b"fixture", b"retained"),
                    ],
                }
            )

        scope = self.scope()
        app = BoundaryMiddleware(
            downstream, self.settings.key_file, routes={"/v1/turn": "turn"}
        )
        await app(scope, receive, self.collect(sent))
        self.assertEqual(
            received,
            [
                {
                    "type": "http.request",
                    "body": self.body,
                    "more_body": False,
                },
                {"type": "http.disconnect"},
            ],
        )
        self.assertEqual(
            sent[0]["headers"],
            [
                (b"fixture", b"retained"),
                (b"cache-control", b"no-store"),
                (b"x-content-type-options", b"nosniff"),
                (b"x-request-id", scope["state"]["request_id"].encode()),
            ],
        )
