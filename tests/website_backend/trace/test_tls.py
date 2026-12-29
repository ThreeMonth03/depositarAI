"""Check that the TLS exchange keeps the question out of ordinary logs."""

import json
import socket
import subprocess
import tempfile
import threading
import time
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import uvicorn

from depositarai.api.conversation.app import create_app as create_api
from depositarai.api.shared.admission import RERANK_REPLAY_FIELD
from depositarai.api.shared.config import Settings
from depositarai.trace.contract import validate_event
from depositarai.trace.store import TraceStore
from depositarai.website_backend.app import create_app
from depositarai.website_backend.upstream import Upstream
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import (
    KEY,
    ConversationFixture,
    ranked_with_digests,
)
from tests.support.private_files import private_text

from .fixtures import TraceFixture


def local_tls_server(test, app, directory):
    cert, key = directory / "server.pem", directory / "server.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-out",
            str(cert),
            "-keyout",
            str(key),
        ],
        capture_output=True,
        check=True,
        timeout=15,
    )
    listener = socket.socket()
    test.addCleanup(listener.close)
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            app, ssl_certfile=cert, ssl_keyfile=key, log_config=None
        )
    )
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [listener]}, daemon=True
    )
    thread.start()

    def stop():
        server.should_exit = True
        thread.join(5)
        test.assertFalse(thread.is_alive())

    test.addCleanup(stop)
    deadline = time.monotonic() + 5
    while (
        not server.started
        and thread.is_alive()
        and time.monotonic() < deadline
    ):
        time.sleep(0.01)
    test.assertTrue(server.started)
    return f"https://127.0.0.1:{port}", cert


class ConsentedWebsiteTests(TraceFixture):
    def _translated_website(self, directory, translation):
        backend = ConversationFixture()
        backend.plan = {
            "kind": "new_search",
            "topic": "climate observations",
        }
        backend.translation = {"topic_zh": translation}
        original = backend.call

        async def translated(operation, payload, timeout):
            if operation == "rerank":
                return ranked_with_digests([1.0] * len(payload["passages"]))
            return await original(operation, payload, timeout)

        backend.call = translated
        key = private_text(directory / "key", KEY + "\n")
        api = create_api(
            Settings(
                "b" * 40,
                "b" * 64,
                Path("/catalog") / ("sha256-" + "1" * 64),
                key,
                rerank_enabled=True,
            ),
            backend,
        )
        upstream, ca = local_tls_server(self, api, directory)
        settings = replace(
            self.settings,
            upstream=upstream,
            key_file=key,
            upstream_ca_file=ca,
            trace_root=directory / "traces",
        )
        client = ASGITestClient(create_app(settings, Upstream(settings)))
        self.addCleanup(client.close)
        return client, TraceStore(settings.trace_root)

    def test_tls_consent_trace_does_not_log_query_or_translation(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        translation = "氣候觀測翻譯"
        query = "Find climate observations original-sentinel"
        client, store = self._translated_website(
            Path(temporary.name), translation
        )
        records = self.record_debug_logs()
        value, headers = self.session(client)
        identifier = value["trace"]["shared_search_id"]
        response = self.turn(client, headers, query=query)
        self.assertEqual(200, response.status_code)
        reply = response.json()
        words = reply["result"].pop("search_words")
        self.assertEqual(translation, words["translation"])
        self.assertNotIn(translation, json.dumps(reply, ensure_ascii=False))
        self.assertNotIn(RERANK_REPLAY_FIELD, response.text)
        self._wait_trace_status(client, headers, "capture_status", "captured")
        self._assert_translation_trace(store, identifier, query, translation)

        withdrawn = client.request(
            "PATCH", "/api/session", json={"capture": False}, headers=headers
        )
        self.assertEqual(200, withdrawn.status_code)
        self._wait_trace_status(client, headers, "deletion_status", "complete")
        self.assertFalse((store.root / identifier).exists())
        for path in store.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(query.encode(), path.read_bytes())
                self.assertNotIn(translation.encode(), path.read_bytes())
        self.assertEqual(
            200, self.turn(client, headers, version=1, query=query).status_code
        )
        self.assertFalse((store.root / identifier).exists())
        logged = "\n".join(records.messages)
        self.assertIn("receive_response_headers.complete", logged)
        for text in (query, "original-sentinel", translation):
            self.assertNotIn(text, logged)
            escaped = json.dumps(text)[1:-1]
            self.assertNotIn(escaped, logged)
            self.assertNotIn(escaped.replace("\\", "\\\\"), logged)

    def _assert_translation_trace(self, store, identifier, query, translation):
        event = validate_event(store.export(identifier)["events"][0])
        self.assertIn(query, json.dumps(event, ensure_ascii=False))
        replay = event["output"]["search"]["rerank_replay"]
        self.assertEqual(
            [
                {
                    "text": translation,
                    "sha256": sha256(translation.encode()).hexdigest(),
                }
            ],
            replay["queries"],
        )
