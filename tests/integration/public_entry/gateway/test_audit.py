"""Check event classification, privacy and rollback IDs."""

import json
import os
import re

import pytest

from tests.support.public_entry_images import (
    WEB_COMMAND,
)

from .fixtures import ProxyGatewayFixture

AUDIT_IPV6 = "2001:db8:abcd:12ff::73"


class ProxyAuditFixture(ProxyGatewayFixture):
    @classmethod
    def configure_website_servers(cls, root, services, base):
        super().configure_website_servers(root, services, base)
        api = services["conversation-api"]
        api["mem_limit"] = "256m"
        api["entrypoint"] = [
            "python",
            "-B",
            "-m",
            "uvicorn",
            "tests.support.public_entry.fixture:audit_api",
            "--factory",
            "--host",
            "0.0.0.0",
            "--port",
            "8000",
            "--limit-concurrency",
            "16",
            "--no-access-log",
            "--no-proxy-headers",
        ]

    def _records(self, identifier):
        logs = self.command(["docker", "logs", identifier])
        rows, audit_text = [], []
        for line in (logs.stdout + logs.stderr).splitlines():
            if line.startswith("{"):
                row = json.loads(line)
                if row.get("event") == "defense_count":
                    self.assertEqual(row.keys(), {"event", "defense", "total"})
                    self.assertIs(type(row["total"]), int)
                rows.append(row)
                line = self._audit_text(row, line)
            audit_text.append(line)
        self._assert_private("\n".join(audit_text))
        return rows

    def _audit_text(self, row, line):
        # The synthetic query is allowed only in the versioned turn event's
        # analysis field. Scan the rest of the log for all private inputs.
        if (
            row.get("schema_version") == 1
            and row.get("event") == "turn"
            and row.get("source") in {"api", "bff"}
        ):
            self.assertNotIn("question_raw", row)
            question = row.get("question_analysis")
            if isinstance(question, str):
                return json.dumps(
                    {
                        **row,
                        "question_analysis": question.replace(
                            "synthetic_audit_query", "[fixture question]"
                        ),
                    },
                    ensure_ascii=False,
                )
        return line

    def _assert_private(self, raw):
        forbidden = {
            "user_agent": (
                "synthetic-audit-agent",
                "public-entry-contract-fixture",
            ),
            "query": ("synthetic_audit_query",),
            "path": ("synthetic-audit-path",),
            "cookie": ("synthetic-audit-cookie",),
            "source_ipv4": ("192.0.2.73",),
            "source_ipv6": (AUDIT_IPV6,),
            "client_request_id": ("0123456789abcdef" * 2,),
            "credential": tuple(secret * 64 for secret in "abcdef"),
        }
        path = self.compose_file.parent / "audit-secrets.json"
        if path.is_file() and path.stat().st_size:
            secrets = json.loads(path.read_text())
            forbidden.update(
                {name: (value,) for name, value in secrets.items()}
            )
        for field, values in forbidden.items():
            if any(value in raw for value in values):
                self.fail(field)
        text = raw.replace("http://0.0.0.0:8000", "[listener]")
        if re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", text):
            self.fail("source_ipv4")

    def _service_records(self, role):
        identifier = self.compose("ps", "-q", role).stdout.strip()
        self.assertTrue(identifier, role)
        return self._records(identifier)

    def _assert_application_record(self, rows, request_id, event, route):
        self.assertTrue(
            any(
                (row.get("request_id"), row.get("event"), row.get("route"))
                == (request_id, event, route)
                for row in rows
            ),
            (request_id, event, route),
        )

    def _assert_anubis_request_logging_is_suppressed(self):
        identifier = self.compose("ps", "-q", "antibot").stdout.strip()
        logging = self.command(
            [
                "docker",
                "inspect",
                "--format",
                "{{json .HostConfig.LogConfig}}",
                identifier,
            ]
        ).stdout.strip()
        self.assertEqual(
            json.loads(logging),
            {"Type": "local", "Config": {"max-size": "10m", "max-file": "3"}},
        )

        logs = self.command(["docker", "logs", identifier])
        self.assertFalse(logs.stdout or logs.stderr, "Anubis emitted logs")


@pytest.mark.docker(job="entry-policy-runtime")
class ProxyAnubisLoggingMutationTests(ProxyAuditFixture):
    @classmethod
    def configure_website(cls, root, services):
        super().configure_website(root, services)
        services["antibot"]["environment"]["SLOG_LEVEL"] = "ERROR"

    def test_error_level_fails_the_privacy_assertion(self):
        self.public_probe("office-audit-invalid-proof")
        with self.assertRaisesRegex(AssertionError, "Anubis emitted logs"):
            self._assert_anubis_request_logging_is_suppressed()
        identifier = self.compose("ps", "-q", "antibot").stdout.strip()
        logs = self.command(["docker", "logs", identifier])
        self.assertIn('"msg":"challenge failed"', logs.stderr)


@pytest.mark.docker(job="entry-policy")
class ProxyAbuseTests(ProxyAuditFixture):
    @classmethod
    def profile_overrides(cls, root):
        return {
            **super().profile_overrides(root),
            "abuse_allowlist": (f"{AUDIT_IPV6}/128",),
        }

    @classmethod
    def configure_website(cls, root, services):
        super().configure_website(root, services)
        # Model an IPv6 browser at the trusted proxy with an IPv4 bridge.
        config = cls.proxy.certs / "vm/nginx.conf"
        source = config.read_text()
        source = source.replace(
            "http {\n",
            "http {\n    map $http_x_fixture_ipv6 $fixture_address {\n"
            f"        1 {AUDIT_IPV6};\n"
            "        default $remote_addr;\n    }\n",
        )
        forwarded = "proxy_set_header X-Real-IP $proxy_protocol_addr;"
        if forwarded not in source:
            raise AssertionError("proxy fixture lost its forwarding rule")
        config.write_text(
            source.replace(
                forwarded, "proxy_set_header X-Real-IP $fixture_address;"
            )
        )
        path = root / "audit-secrets.json"
        path.touch(mode=0o600)
        services["probe"]["volumes"].append(f"{path}:/audit-secrets.json:rw")

    def _assert_edge_record(
        self, rows, name, request_id, event, route, status
    ):
        matching = [
            row
            for row in rows[name]
            if row.get("request_id") == request_id and row["event"] == event
        ]
        self.assertEqual(len(matching), 1, (name, request_id, event))
        record = matching[0]
        self.assertEqual(record["route"], route)
        fields = {"event", "request_id", "route", "status", "duration_ms"}
        optional = {"source"} if name != "native" else set()
        if name in {"native", "public-entry"}:
            optional.add("upstream_request_id")
        if name == "public-edge" and event != "challenge_failed":
            fields.update({"sample_count", "blocked"})
            self.assertIs(type(record["sample_count"]), int)
            self.assertGreaterEqual(record["sample_count"], 1)
            self.assertIn(record["blocked"], {"0", "1"})
        if name == "public-entry":
            fields.add("sample_count")
            self.assertRegex(record["sample_count"], r"^(?:[1-9][0-9]*)?$")
        self.assertLessEqual(fields, record.keys())
        self.assertLessEqual(record.keys(), fields | optional)
        self.assertIs(type(record["status"]), int)
        self.assertEqual(record["status"], status)
        self.assertIs(type(record["duration_ms"]), int)
        self.assertGreaterEqual(record["duration_ms"], 0)
        if name != "native" and event != "request":
            self.assertRegex(record["source"], r"^[0-9a-f]{32}$")
        return record.get("source")

    def test_classifies_apisix_rejections(self):
        ids = json.loads(self.public_probe("office-audit-apisix").stdout)
        rows = {"public-entry": self._service_records("public-entry")}
        for event, route in (("quota", "turn"), ("rate_limit", "health")):
            with self.subTest(event=event):
                self._assert_edge_record(
                    rows, "public-entry", ids[event], event, route, 429
                )

    def test_classifies_anubis_proof_responses(self):
        ids = json.loads(self.public_probe("office-audit-proofs").stdout)
        self._assert_anubis_request_logging_is_suppressed()
        rows = {"public-edge": self._service_records("public-edge")}
        for event, status in (
            ("challenge_passed", 302),
            ("challenge_retry", 302),
            ("challenge_rejected", 403),
        ):
            with self.subTest(event=event):
                self._assert_edge_record(
                    rows, "public-edge", ids[event], event, "static", status
                )

    def test_joins_edge_events_and_real_application_records(self):
        ids = json.loads(self.public_probe("office-audit").stdout)
        secrets = self.compose_file.parent / "audit-secrets.json"
        self.assertEqual(
            set(json.loads(secrets.read_text())),
            {
                "pass_cookie",
                "search_token",
            },
        )
        edge, direct = json.loads(self.public_probe("direct-audit").stdout)
        rows = {
            role: self._service_records(role)
            for role in (
                "vm-proxy",
                "public-edge",
                "public-entry",
                "release-a",
                "conversation-api",
            )
        }
        rows["origin"] = self._records(self.proxy.origin_identity()[0])
        rows["native"] = self._records(self.gateway.project + "-web-nginx-1")
        for name in (
            "vm-proxy",
            "origin",
            "public-edge",
            "public-entry",
            "native",
        ):
            with self.subTest(hop=name):
                self._assert_edge_record(
                    rows, name, ids["turn"], "request", "turn", 200
                )
        for name in ("release-a", "conversation-api"):
            self._assert_application_record(
                rows[name], ids["turn"], "request", "turn"
            )
        self._assert_observed_denials(rows, ids)
        self._assert_listener_overload(rows, ids)
        self._assert_application_record(
            rows["release-a"], direct, "request", "static"
        )
        self._assert_application_record(
            rows["release-a"], edge, "request", "health"
        )

    def _assert_listener_overload(self, rows, ids):
        self._assert_edge_record(
            rows,
            "native",
            ids["website_overload"],
            "upstream_503",
            "health",
            502,
        )
        self._assert_application_record(
            rows["release-a"], ids["api_overload"], "upstream_503", "turn"
        )
        for name, event in (
            ("release-a", "website_overload"),
            ("conversation-api", "api_overload"),
        ):
            self.assertFalse(
                any(row["request_id"] == ids[event] for row in rows[name])
            )

    def _assert_observed_denials(self, rows, ids):
        first = self._assert_edge_record(
            rows, "public-edge", ids["issued"], "challenge", "static", 403
        )
        second = self._assert_edge_record(
            rows, "public-edge", ids["gated"], "challenge_failed", "turn", 401
        )
        self.assertEqual(first, second)
        self._assert_edge_record(
            rows, "public-entry", ids["denied"], "deny", "other", 404
        )


@pytest.mark.docker(job="entry-policy")
class ProxyRollbackAuditTests(ProxyAuditFixture):
    @classmethod
    def configure_website_servers(cls, root, services, base):
        super().configure_website_servers(root, services, base)
        old = services["release-a"]
        if os.environ.get("DEPOSITAR_TEST_ROLLBACK_WEB_IMAGE"):
            old["image"] = cls.image("DEPOSITAR_TEST_ROLLBACK_WEB_IMAGE", "")
        else:
            # Keep the old website server's IDs with the regular CI image.
            # All requests still go through its real ASGI and API clients.
            old["command"] = [
                "python",
                "-c",
                "from unittest.mock import patch; "
                "patch('depositarai.website_backend.boundary."
                "adopt_authenticated_id', lambda scope: None).start(); "
                "from uvicorn.main import main; main()",
                *WEB_COMMAND[3:],
            ]

    def _assert_browser_join(self, release, source, *, rolled_back):
        browser_id = self.public_probe(
            "office-audit-rollback", source
        ).stdout.strip()
        native = self._records(self.gateway.project + "-web-nginx-1")
        records = [
            row
            for row in native
            if row.get("request_id") == browser_id
            and row.get("route") == "turn"
        ]
        self.assertEqual(len(records), 1)
        upstream_id = records[0].get("upstream_request_id", "")
        if rolled_back:
            self.assertRegex(upstream_id, r"^[0-9a-f]{32}$")
            self.assertNotEqual(upstream_id, browser_id)
        else:
            self.assertEqual(upstream_id, "")
        for role in (release, "conversation-api"):
            self._assert_application_record(
                self._service_records(role),
                upstream_id or browser_id,
                "request",
                "turn",
            )

    def test_can_follow_browser_id_after_website_rollback(self):
        self.gateway.switch(self.revisions[1])
        self._assert_browser_join("release-b", "client-a", rolled_back=False)
        self.gateway.switch(self.revisions[0])
        self._assert_browser_join("release-a", "client-b", rolled_back=True)
