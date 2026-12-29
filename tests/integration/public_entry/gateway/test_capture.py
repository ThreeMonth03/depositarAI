"""Check consented capture through both listeners."""

import json
import os
import time

import pytest

from depositarai import private_io
from depositarai.operations.deployment import (
    session_redis_config,
)
from depositarai.website_backend.site_notice import ALLOWANCE_KEY_FILE
from depositarai.website_backend.site_notice import MOUNT as NOTICE_MOUNT
from scripts.ci.web import web_sessions

from .fixtures import NativePublicGatewayFixture


@pytest.mark.docker(job="entry-policy")
class NativePublicTraceTests(NativePublicGatewayFixture):
    @classmethod
    def configure_website_servers(cls, root, services, base):
        super().configure_website_servers(root, services, base)
        cls.trace_root = root / "traces"
        cls.trace_root.mkdir(mode=0o700)
        web = services["release-a"]
        web["environment"]["WEB_SHARED_SEARCHES_ROOT"] = (
            "/run/depositar/traces"
        )
        web["volumes"].append(f"{cls.trace_root}:/run/depositar/traces")
        cls.configure_capture_allowances(root, services, web)

    @classmethod
    def configure_capture_allowances(cls, root, services, web):
        service = web_sessions.provision(root)
        service["networks"] = ["release"]
        services[session_redis_config.SERVICE] = service
        web["depends_on"] = {
            session_redis_config.SERVICE: {"condition": "service_healthy"}
        }
        web["environment"].update(
            WEB_SESSION_REDIS_HOST=session_redis_config.SERVICE,
            WEB_SESSION_REDIS_PASSWORD_FILE=session_redis_config.SECRET_TARGET,
            WEB_OPERATOR_NAME="Example Operator",
            WEB_OPERATOR_EMAIL="privacy@example.test",
        )
        web["volumes"].append(web_sessions.password_mount(root))

        fd = private_io.open_directory(root / "site-notice", create=True)
        try:
            private_io.write_file(
                fd, ALLOWANCE_KEY_FILE, b"e" * 64, max_bytes=64
            )
        finally:
            os.close(fd)
        web["volumes"].append(
            web_sessions.bind_mount(root / "site-notice", str(NOTICE_MOUNT))
        )

    def test_both_listeners_capture_consented_turns(self):
        self.check_public_capture()
        self.check_private_capture()

    def check_public_capture(self):
        query = "尋找沿岸潮位觀測"
        identifier = self.public_probe("native-trace", query).stdout.strip()
        self.assertRegex(identifier, r"^[0-9a-f]{32}$")
        event = self.read_captured_turn(identifier)
        self.assertEqual(event["input"]["query"], query)
        self.assertEqual(event["shared_search_id"], identifier)
        self.assertEqual(
            event["identities"]["bff_revision"], self.revisions[0]
        )

    def check_private_capture(self):
        status, access = self.private_json(
            "GET", "/api/access", headers={"X-Depositar-Access-Version": "3"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(access["mode"], "private")
        policy = access["trace_policy"]
        self.assertIs(policy["available"], True)
        status, session = self.private_json(
            "POST",
            "/api/session",
            payload={
                "capture": True,
                "consent_version": policy["consent_version"],
            },
        )
        self.assertEqual(status, 200)
        self.assertNotIn("revision", session)
        self.assertIs(session["trace"]["enabled"], True)

        query = "尋找河口潮汐資料"
        status, turn = self.private_json(
            "POST",
            "/api/turn",
            payload={"query": query, "version": 0},
            headers={"Authorization": "Bearer " + session["token"]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(turn["version"], 1)
        identifier = session["trace"]["shared_search_id"]
        self.assertRegex(identifier, r"^[0-9a-f]{32}$")
        event = self.read_captured_turn(identifier)
        self.assertEqual(
            event["identities"]["bff_revision"], self.revisions[0]
        )
        self.assertEqual(event["shared_search_id"], identifier)
        self.assertEqual(
            event["consent"]["consent_version"], policy["consent_version"]
        )
        self.assertEqual(event["input"]["query"], query)

    def read_captured_turn(self, identifier):
        path = self.trace_root / identifier / "turn-001.json"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not path.is_file():
            time.sleep(0.05)
        self.assertTrue(path.is_file(), "consented turn was not written")
        return json.loads(path.read_text(encoding="utf-8"))
