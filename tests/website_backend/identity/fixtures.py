"""Provide a website client with authenticated guest headers."""

import hashlib
import hmac
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from depositarai.website_backend.app import create_app
from depositarai.website_backend.sessions import Sessions
from tests.support.asgi_client import ASGITestClient
from tests.support.private_files import private_text
from tests.support.web_support import (
    EDGE_KEY,
    SETTINGS,
    FakeUpstream,
    public_headers,
)

NONCE = "0123456789abcdef" * 2
PROOF = hmac.new(
    EDGE_KEY.encode(),
    b"depositar-quota-refund:" + NONCE.encode(),
    hashlib.sha256,
).hexdigest()


class PublicIdentityFixture(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.secret = private_text(root / "edge-key", EDGE_KEY + "\n")
        self.store, self.upstream = Sessions(), FakeUpstream()
        self.client = ASGITestClient(
            create_app(
                replace(SETTINGS, edge_secret_file=self.secret),
                self.upstream,
                self.store,
            ),
            raise_app_exceptions=False,
        )
        self.addCleanup(self.client.close)
        self.headers = public_headers()

    def turn(self, token, version=0, headers=(), *, query="氣候"):
        return self.client.post(
            "/api/turn",
            json={"query": query, "version": version},
            headers=[
                *self.headers.items(),
                ("Authorization", "Bearer " + token),
                *headers,
            ],
        )
