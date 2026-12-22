"""Exercise heartbeat delivery and deployment with loopback fixtures only."""

import fcntl
import http.client
import io
import json
import logging
import os
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from base64 import b64decode
from collections import deque
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from zipfile import ZipFile

import pytest

from search.operations import cli, config
from search.operations.deployment import k3s_refresh_status
from search.operations.deployment.frontend import health as frontend_health
from search.operations.heartbeat import operator, runner, settings, units
from search.operations.shared import refresh_status
from search.operations.shared.paths import repository_root
from search.serialization import canonical_json, strict_json
from tests.operations.test_config import UUIDS

pytestmark = pytest.mark.unit

HOST_ID = "8421812e-4ced-409d-abae-789c97d625e8"
OFFICE_ID = "c560a26a-c71e-45fa-8f84-c455668663b1"
REFRESH_ID = "c390f792-f2e3-44ec-b50c-ab774355f195"
PING_IDS = (HOST_ID, OFFICE_ID)
PING_HOST = "ping.example.test"
URLS = dict(
    zip(settings.CHECKS, (f"https://{PING_HOST}/{x}" for x in PING_IDS))
)
OFFICE_ORIGIN = "https://office.example.test"
HOME = (
    b'<div id="root"></div><script src="/assets/app.js"></script>'
    b'<link href="/assets/app.css">'
)


class HeartbeatFixtures(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="heartbeat-fixture-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.urls_path = self.root / "urls.json"
        self.write(self.urls_path, URLS)
        self.config = settings.parse(
            {
                "enabled": True,
                "urls_file": str(self.urls_path),
                "allowed_hosts": [PING_HOST],
            },
            self.root,
        )

    def write(self, path, value):
        path.write_bytes(canonical_json(value))
        path.chmod(0o600)

    def assert_sanitized(self, *outputs):
        # Deliberately omit the output itself if an assertion detects a leak.
        text = repr(outputs)
        self.assertFalse(
            any(
                value in text
                for value in (*PING_IDS, REFRESH_ID, *URLS.values())
            ),
            "heartbeat secret leaked",
        )

    def product_settings(self, heartbeat):
        return {
            "schema_version": 2,
            "catalog_storage": "docker-volume",
            "state_root": str(self.root / "state"),
            "model_volume": config.model_volume_name(
                config.ModelDigests("a" * 64, "b" * 64, "c" * 64)
            ),
            "model_digests": {
                "api": "a" * 64,
                "embedding": "b" * 64,
                "reranker": "c" * 64,
            },
            "gpus": {
                "scope": UUIDS[0],
                "planner": list(UUIDS[1:3]),
                "reranker": UUIDS[3],
            },
            "cache_ttl_seconds": 0,
            "heartbeat": heartbeat,
        }

    def call_cli(self, *args, heartbeat=None, **fields):
        product = self.root / "product.json"
        self.write(product, {**self.product_settings(heartbeat), **fields})
        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            code = cli.main(["--config", str(product), *args])
        self.assert_sanitized(output.getvalue(), error.getvalue())
        return code, json.loads(output.getvalue() or error.getvalue())


class HeartbeatDeadlineTests(HeartbeatFixtures):
    def test_ping_reply_body_shares_the_total_timeout(self):
        now = 100.0
        deadline = now + 2
        body_reads = []

        def run_worker(command, *, input, timeout, **_options):
            nonlocal now
            task = strict_json(input)
            if task["action"] == "probe":
                now += 0.75
                return subprocess.CompletedProcess(command, 0, b"ok")

            def stall_body(size):
                nonlocal now
                body_reads.append(size)
                now += timeout
                self.assertLess(now, deadline)
                raise subprocess.TimeoutExpired(command, timeout)

            wire = io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n")
            response = http.client.HTTPResponse(
                Mock(makefile=Mock(return_value=wire))
            )
            response.begin()
            with patch.object(wire, "read", side_effect=stall_body):
                connection.getresponse.return_value = response
                code = runner._network_call(task)
            return subprocess.CompletedProcess(command, 0, code.encode())

        with (
            patch.object(runner, "monotonic", lambda: now),
            patch.object(runner.subprocess, "run", side_effect=run_worker),
            patch.object(runner, "_connection") as connect,
        ):
            connection = connect.return_value
            result = runner.run_once(
                self.root / "heartbeat",
                ["fixture-worker"],
                URLS["host"],
                runner.Probe("https://website.example.test", True),
                2,
            )

        self.assertEqual([2, 2], body_reads)
        self.assertIsNone(result["last_sent"])
        self.assertEqual(result["last_attempt"]["delivery"], "timeout")


class HeartbeatSettingsTests(HeartbeatFixtures):
    def test_standalone_host_and_office_use_existing_configuration(self):
        entry = self.root / "entry.json"
        self.write(
            entry, {"schema_version": 1, "public_origin": OFFICE_ORIGIN}
        )
        entry.chmod(0o400)
        fields = {
            "heartbeat": self.config.to_dict(),
            "native_public_entry": str(entry),
        }
        with (
            patch.object(config, "load_config", side_effect=AssertionError),
            patch.object(
                operator.runner,
                "run_once",
                return_value={"last_attempt": {"delivery": "delivered"}},
            ) as run,
            patch.object(
                operator,
                "_office",
                return_value=b'{"state":"no_receipt"}',
            ) as office,
        ):
            code, run_report = self.call_cli("heartbeat", "run-host", **fields)
            doctor_code, report = self.call_cli(
                "doctor",
                "--heartbeat-only",
                "--heartbeat-office-ssh",
                "fixture-office",
                **fields,
            )
        self.assertEqual((code, doctor_code), (0, 0))
        self.assertEqual(run_report["status"], "ok")
        self.assertEqual(run.call_args.args[0], self.root / "state/heartbeat")
        self.assertEqual(run.call_args.args[2], URLS["host"])
        self.assertEqual(report["heartbeat"]["configuration"], "ready")
        self.assertEqual(
            report["heartbeat"]["office_vm"], {"state": "no_receipt"}
        )
        office.assert_called_once_with("status", "fixture-office")

    def test_disabled_defaults_and_config_roundtrip(self):
        product = config.validate_config(
            self.product_settings({}), home=self.root
        )
        heartbeat = product.heartbeat
        self.assertFalse(heartbeat.enabled)
        self.assertEqual(
            heartbeat.urls_file,
            self.root / ".config/depositarai/heartbeat-urls",
        )
        self.assertEqual(heartbeat.allowed_hosts, ("hc-ping.com",))
        self.assertEqual(heartbeat.host, settings.Schedule("depositar-host"))
        self.assertEqual(
            heartbeat.office_vm, settings.Schedule("depositar-office-vm")
        )
        self.assertEqual(heartbeat.host_check, "frontend")
        self.assertNotIn("refresh_check", heartbeat.to_dict())
        self.assertEqual(config.validate_config(product.to_dict()), product)
        with patch.object(settings, "read_urls", side_effect=AssertionError):
            result, report = self.call_cli(
                "doctor", "--heartbeat-only", heartbeat={}
            )
        self.assertEqual(result, 0)
        self.assertEqual(report["heartbeat"], {"configuration": "disabled"})

    def test_invalid_values_are_fixed_cli_codes(self):
        tests = (
            ({"enabled": 1}, "heartbeat_settings_invalid"),
            (
                {"host": {"timeout_seconds": True}},
                "heartbeat_schedule_invalid",
            ),
            (
                {"office_vm": {"interval_seconds": 5}},
                "heartbeat_schedule_invalid",
            ),
            ({"urls_file": URLS["host"]}, "heartbeat_urls_path_invalid"),
            ({"host_check": ["frontend"]}, "heartbeat_checker_invalid"),
            ({"refresh_check": "true"}, "refresh_config"),
            ({"allowed_hosts": [URLS["host"]]}, "heartbeat_hosts_invalid"),
            ({"unknown": URLS["host"]}, "heartbeat_settings_invalid"),
            (None, "heartbeat_settings_invalid"),
        )
        for value, code in tests:
            with self.subTest(code=code):
                result, report = self.call_cli(
                    "heartbeat", "run-host", heartbeat=value
                )
                self.assertEqual(result, 1)
                self.assertEqual(report["error_code"], code)

    def test_check_names_default_and_roundtrip(self):
        default = config.validate_config(
            self.product_settings({}), home=self.root
        ).heartbeat.to_dict()
        self.assertEqual(default["host"]["name"], "depositar-host")
        self.assertEqual(default["office_vm"]["name"], "depositar-office-vm")
        overrides = {
            "host": {"name": "Primary host"},
            "office_vm": {"name": "Office edge 2", "interval_seconds": 600},
        }
        product = config.validate_config(
            self.product_settings(overrides), home=self.root
        )
        public = product.to_dict()
        for key, schedule in overrides.items():
            self.assertEqual(
                public["heartbeat"][key]["name"], schedule["name"]
            )
        self.assertEqual(config.validate_config(public), product)

    def test_invalid_check_names_are_rejected_with_a_fixed_code(self):
        for name in (None, 1, "", " ", "a" * 65, "ok\nline", URLS["host"]):
            with self.subTest(kind=type(name), size=len(str(name))):
                result, report = self.call_cli(
                    "heartbeat", "run-host", heartbeat={"host": {"name": name}}
                )
                self.assertEqual(result, 1)
                self.assertEqual(
                    report["error_code"], "heartbeat_schedule_invalid"
                )

    def test_secret_permissions_owner_and_links(self):
        for mode in (0o400, 0o640, 0o644):
            with self.subTest(mode=mode):
                self.urls_path.chmod(mode)
                self.secret_error("heartbeat_urls_unsafe")
        self.urls_path.chmod(0o600)
        with patch("os.geteuid", return_value=os.geteuid() + 1):
            self.secret_error("heartbeat_urls_unsafe")
        link = self.root / "link"
        link.symlink_to(self.urls_path)
        self.secret_error("heartbeat_urls_unsafe", link)
        link.unlink()
        os.link(self.urls_path, link)
        self.secret_error("heartbeat_urls_unsafe")
        link.unlink()
        self.assertEqual(
            settings.read_urls(self.urls_path, (PING_HOST,)), URLS
        )

    def secret_error(self, code, path=None):
        with self.assertRaises(settings.HeartbeatSettingsError) as raised:
            settings.read_urls(path or self.urls_path, (PING_HOST,))
        self.assert_sanitized(str(raised.exception), repr(raised.exception))
        self.assertEqual(str(raised.exception), code)

    def test_secret_rejects_an_ancestor_symlink(self):
        real = self.root / "real"
        private = real / "private"
        private.mkdir(parents=True)
        self.write(private / "urls.json", URLS)
        alias = self.root / "alias"
        alias.symlink_to(real, target_is_directory=True)
        self.secret_error("heartbeat_urls_unsafe", alias / "private/urls.json")

    def test_secret_rejects_same_target_with_explicit_https_default_port(self):
        url = URLS["office_vm"].replace(PING_HOST, PING_HOST + ":443")
        self.write(self.urls_path, {**URLS, "host": url})
        self.secret_error("heartbeat_urls_invalid")
        self.write(self.urls_path, {**URLS, "office_vm": url})
        self.assertEqual(
            settings.read_urls(self.urls_path, (PING_HOST,)), URLS
        )

    def test_refresh_url_is_optional_and_must_be_distinct_and_valid(self):
        refresh = f"https://{PING_HOST}/{REFRESH_ID}"
        for value, expected in (
            (refresh, {**URLS, "refresh": refresh}),
            (URLS["host"].replace(PING_HOST, PING_HOST + ":443"), URLS),
            ("http://example.test/refresh", URLS),
        ):
            with self.subTest(value=value):
                self.write(self.urls_path, {**URLS, "refresh": value})
                self.assertEqual(
                    settings.read_urls(self.urls_path, (PING_HOST,)), expected
                )

    def test_secret_url_scheme_host_and_shape(self):
        examples = (
            (
                f"https://unlisted.example.test/{HOST_ID}",
                "heartbeat_url_host_denied",
            ),
            (
                f"https://{PING_HOST}.example.test/{HOST_ID}",
                "heartbeat_url_host_denied",
            ),
            (f"http://{PING_HOST}/{HOST_ID}", "heartbeat_url_invalid"),
            (f"https://{PING_HOST}/{HOST_ID}?foo", "heartbeat_url_invalid"),
            (f"https://user@{PING_HOST}/{HOST_ID}", "heartbeat_url_invalid"),
            (f"https://{PING_HOST}/{HOST_ID}/", "heartbeat_url_invalid"),
            (f"https://{PING_HOST}/{HOST_ID}/fail", "heartbeat_url_invalid"),
            (URLS["office_vm"], "heartbeat_urls_invalid"),
        )
        for url, code in examples:
            with self.subTest(code=code):
                self.write(self.urls_path, {**URLS, "host": url})
                self.secret_error(code)
        self.urls_path.write_text('{"host": "x", "host": "y"}')
        self.secret_error("heartbeat_urls_invalid")

    def test_doctor_and_run_host_report_unsafe_secrets_without_probing(self):
        self.urls_path.chmod(0o644)
        with patch.object(runner, "run_once", side_effect=AssertionError):
            result, report = self.call_cli(
                "doctor", "--heartbeat-only", heartbeat=self.config.to_dict()
            )
            exit_code, failure = self.call_cli(
                "heartbeat", "run-host", heartbeat=self.config.to_dict()
            )
        self.assertEqual(result, 1)
        self.assertEqual(report["heartbeat"]["configuration"], "incomplete")
        self.assertEqual(report["heartbeat"]["code"], "heartbeat_urls_unsafe")
        self.assertEqual(exit_code, 1)
        self.assertEqual(failure["error_code"], "heartbeat_urls_unsafe")


class HeartbeatBudgetTests(HeartbeatFixtures):
    def test_timeout_still_delivers_fail_within_total_budget(self):
        budget = 2
        ping_duration = 0.25
        now = 100.0
        deadline = now + budget
        actions = []

        def run_worker(command, **options):
            nonlocal now
            task = strict_json(options["input"])
            action = task["action"]
            actions.append(action)
            limit = options["timeout"]
            self.assertLessEqual(now + limit, deadline)
            if action == "probe" or limit < ping_duration:
                now += limit
                raise subprocess.TimeoutExpired(command, limit)
            now += ping_duration
            code = runner._network_call(task)
            return subprocess.CompletedProcess(
                command, 0, code.encode("ascii")
            )

        with (
            patch.object(runner, "monotonic", lambda: now),
            patch.object(runner.subprocess, "run", side_effect=run_worker),
            patch.object(runner, "_connection") as connect,
        ):
            connection = connect.return_value
            reply = connection.getresponse.return_value.__enter__.return_value
            reply.status = 200
            reply.length = 0
            reply.read.return_value = b"OK"
            result = runner.run_once(
                self.root / "heartbeat",
                ["fixture-worker"],
                URLS["host"],
                runner.Probe("https://website.example.test", True),
                budget,
            )

        self.assertEqual(actions, ["probe", "ping"])
        self.assertLess(now, deadline)
        self.assert_sanitized(result)
        self.assertEqual(result["last_attempt"]["delivery"], "delivered")
        self.assertIsNotNone(result["last_sent"])
        self.assertEqual(result["last_sent"]["code"], "checker_timeout")
        connection.request.assert_called_once_with(
            "POST",
            f"/{HOST_ID}/fail",
            body=canonical_json({"status": "fail", "code": "checker_timeout"}),
            headers={"Content-Type": "application/json"},
        )


class LoopbackHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        # The request path is the synthetic secret.
        pass

    def do_GET(self):
        self.server.get_paths.append(self.path)
        status, body, mime = {
            "/healthz": (
                self.server.health_status,
                b'{"status":"ok"}',
                "application/json",
            ),
            "/": (200, self.server.home, "text/html"),
            "/assets/app.js": self.server.javascript,
            "/assets/app.css": (200, b"body {}", "text/css"),
        }[self.path]
        self.send_response(status)
        length = self.server.content_lengths.get(self.path, len(body))
        self.send_header("Content-Length", str(length))
        self.send_header("Content-Type", mime)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.server.pings.append(
            (
                self.path,
                strict_json(
                    self.rfile.read(int(self.headers["Content-Length"]))
                ),
            )
        )
        status = (
            self.server.ping_status.popleft()
            if self.server.ping_status
            else 200
        )
        body = (
            self.server.ping_replies.popleft()
            if self.server.ping_replies
            else b"OK"
        )
        self.send_response(status)
        self.send_header("Location", f"/{OFFICE_ID}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class HeartbeatDeliveryTests(HeartbeatFixtures):
    def start_server(self, context=None):
        server = ThreadingHTTPServer(("127.0.0.1", 0), LoopbackHandler)
        if context is not None:
            server.socket = context.wrap_socket(
                server.socket, server_side=True
            )
        server.get_paths = []
        server.pings = []
        server.ping_status = deque()
        server.ping_replies = deque()
        server.health_status = 200
        server.home = HOME
        server.javascript = (200, b"void 0", "application/javascript")
        server.content_lengths = {}
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def setUp(self):
        super().setUp()
        self.website = self.start_server()
        cert, key = self.root / "tls.crt", self.root / "tls.key"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-subj",
                "/CN=127.0.0.1",
                "-addext",
                f"subjectAltName=IP:127.0.0.1,DNS:{PING_HOST}",
                "-days",
                "1",
                "-keyout",
                key,
                "-out",
                cert,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=10,
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
        self.sink = self.start_server(context)
        self.url = f"https://127.0.0.1:{self.sink.server_port}/{HOST_ID}"
        self.receipts = self.root / "heartbeat"
        self.origin = f"http://127.0.0.1:{self.website.server_port}"
        self.enter_env({"SSL_CERT_FILE": str(cert)})

    def enter_env(self, value):
        environment = patch.dict(os.environ, value)
        environment.start()
        self.addCleanup(environment.stop)

    def heartbeat(self, *, worker=None, timeout=5, homepage=True, url=None):
        capture = io.StringIO()
        with redirect_stdout(capture), redirect_stderr(capture):
            result = runner.run_once(
                self.receipts,
                worker or runner.host_worker(),
                url or self.url,
                runner.Probe(self.origin, homepage),
                timeout,
            )
        self.assert_sanitized(capture.getvalue())
        self.assert_sanitized(result)
        for path in self.receipts.rglob("*.json"):
            self.assert_sanitized(path.read_bytes())
        return result

    def test_real_refresh_record_reaches_its_own_ping(self):
        started = datetime.fromisoformat("2026-12-21T19:30:00+00:00")
        ended = started + timedelta(minutes=70)
        directory = self.root / "status"
        directory.mkdir()
        directory.chmod(refresh_status.DIRECTORY_MODE)
        path = directory / "last-run.json"
        config = self.refresh_config(path)
        options = SimpleNamespace(heartbeat_action="run-host")
        refresh_url = self.url.rsplit("/", 1)[0] + "/" + REFRESH_ID
        elapse = (started.isoformat(), "running")

        with (
            patch.object(
                settings,
                "read_urls",
                return_value={
                    "host": self.url,
                    "refresh": refresh_url,
                },
            ),
            patch.object(
                frontend_health, "LOOPBACK_PORT", self.website.server_port
            ),
            patch.object(refresh_status, "PATH", path),
            patch.object(refresh_status, "datetime", wraps=datetime) as clock,
            patch.object(k3s_refresh_status, "_elapse", return_value=elapse),
        ):
            clock.now.return_value = ended
            k3s_refresh_status.write("refreshed", started, ended)
            operator.command(config, options)
            self.assertEqual(
                self.website.get_paths,
                ["/healthz", "/", "/assets/app.css", "/assets/app.js"],
            )
            k3s_refresh_status.write("failed", started, ended)
            operator.command(config, options)
            self.website.home = b"invalid homepage"
            with self.assertLogs(
                "search.operations.deployment.frontend.alert", logging.INFO
            ):
                failed = operator.command(config, options)
            directory.chmod(0o755)
            self.assertEqual(refresh_status.check(path), "refresh_unavailable")
        self.assertEqual(failed["transitions"], ["fault"])
        self.assertEqual(
            self.pings_for(HOST_ID),
            [("", "ok"), ("", "ok"), ("/fail", "homepage_failed")],
        )
        self.assertEqual(
            self.pings_for(REFRESH_ID),
            [
                ("", "ok"),
                ("/fail", "refresh_failed"),
                ("/fail", "refresh_failed"),
            ],
        )
        self.assert_sanitized(failed)

    def test_missing_refresh_url_reports_config_error(self):
        config = self.refresh_config(self.root / "last-run.json")
        with (
            patch.object(
                settings, "read_urls", return_value={"host": self.url}
            ),
            patch.object(
                frontend_health, "LOOPBACK_PORT", self.website.server_port
            ),
        ):
            result = operator.command(
                config, SimpleNamespace(heartbeat_action="run-host")
            )
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(
            result["refresh"]["last_attempt"]["code"], "refresh_config"
        )
        self.assertEqual(self.pings_for(HOST_ID), [("", "ok")])
        self.assertEqual(len(self.sink.pings), 1)

    def refresh_config(self, path):
        heartbeat = settings.parse(
            {
                "enabled": True,
                "refresh_check": True,
                "refresh_status_file": str(path),
            },
            self.root,
        )
        self.assertEqual(
            settings.parse(heartbeat.to_dict(), self.root), heartbeat
        )
        return SimpleNamespace(state_root=self.root, heartbeat=heartbeat)

    def pings_for(self, check_id):
        prefix = f"/{check_id}"
        hits = [
            (path, body)
            for path, body in self.sink.pings
            if path.startswith(prefix)
        ]
        for _, body in hits:
            self.assertEqual(body.keys(), {"status", "code"})
        return [
            (path.removeprefix(prefix), body["code"]) for path, body in hits
        ]

    def test_fresh_success_failure_dedup_recovery_and_sanitized_delivery(self):
        with self.assertLogs(
            "search.operations.deployment.frontend.alert", logging.INFO
        ) as logs:
            good = self.heartbeat()
            self.website.health_status = 503
            fail = self.heartbeat()
            ongoing = self.heartbeat()
            self.website.health_status = 200
            recovered = self.heartbeat()
            stable = self.heartbeat()
            self.website.home = b"unexpected homepage"
            new_fault = self.heartbeat()
        self.assertEqual(
            [
                r["transitions"]
                for r in (good, fail, ongoing, recovered, stable, new_fault)
            ],
            [[], ["fault"], [], ["recovered"], [], ["fault"]],
        )
        self.assertEqual(self.website.get_paths[:2], ["/healthz", "/"])
        success, failure = "/" + HOST_ID, "/" + HOST_ID + "/fail"
        self.assertEqual(
            [path == success for path, _ in self.sink.pings],
            [True, False, False, True, True, False],
        )
        self.assertEqual(self.sink.pings[1][0] == failure, True)
        self.assertEqual(
            [body for _, body in self.sink.pings],
            [
                {"status": "success", "code": "ok"},
                {"status": "fail", "code": "health_failed"},
                {"status": "fail", "code": "health_failed"},
                {"status": "success", "code": "ok"},
                {"status": "success", "code": "ok"},
                {"status": "fail", "code": "homepage_failed"},
            ],
        )
        self.assert_sanitized(
            logs.output, [body for _, body in self.sink.pings]
        )
        events = [
            json.loads(record.getMessage())
            for record in logs.records
            if record.levelno == logging.INFO
        ]
        self.assertEqual(
            [event["kind"] for event in events],
            ["fault", "recovered", "fault"],
        )

    def test_vm_bundle_restarts_with_only_loopback_services(self):
        bundle = self.root / "heartbeat.pyz"
        # Preserve the installed entry point and pin fixture DNS to loopback.
        dns = b"""import socket
resolve = socket.getaddrinfo
socket.getaddrinfo = lambda _, *args, **kw: resolve("127.0.0.1", *args, **kw)
"""
        with (
            ZipFile(io.BytesIO(operator._bundle())) as source,
            ZipFile(bundle, "w") as local,
        ):
            self.assertFalse(
                any(name.endswith("/alert.py") for name in source.namelist())
            )
            for name in source.namelist():
                local.writestr(
                    name,
                    (dns if name == "__main__.py" else b"")
                    + source.read(name),
                )
        origin = f"https://{PING_HOST}:{self.sink.server_port}"
        marker = {"managed_by": units.VM_OWNER}
        self.write(
            self.urls_path, dict(marker, office_vm=f"{origin}/{OFFICE_ID}")
        )
        self.write(
            self.root / "probe.json",
            dict(
                marker,
                origin=origin,
                allowed_hosts=[PING_HOST],
                ca=None,
                schedule={},
            ),
        )
        command = [sys.executable, "-ISB", bundle]
        for health, delivery, transitions in (
            (503, "delivered", ["fault"]),
            (503, "delivered", []),
            (200, "delivered", ["recovered"]),
            (200, "http_error", []),
        ):
            self.sink.health_status = health
            self.sink.ping_status.append(
                302 if delivery == "http_error" else 200
            )
            run = subprocess.run(
                command, cwd=self.root, capture_output=True, timeout=8
            )
            self.assert_sanitized(run.stdout, run.stderr)
            last = strict_json(run.stdout)
            self.assertEqual(last.pop("transitions"), transitions)
            self.assertEqual(last["last_attempt"]["delivery"], delivery)
            endpoint, body = self.sink.pings[-1]
            self.assertEqual(endpoint.endswith("/fail"), health != 200)
            self.assertEqual(
                body,
                {"status": "success", "code": "ok"}
                if health == 200
                else {"status": "fail", "code": "health_failed"},
            )
        receipt = subprocess.check_output(
            [*command, "status"], cwd=self.root, timeout=8
        )
        self.assert_sanitized(receipt)
        self.assertEqual(strict_json(receipt), {"state": "available", **last})
        self.assertEqual(last["last_sent"]["code"], "ok")

    def test_retry_limit_last_sent_and_never_follow_redirect(self):
        self.receipts = self.root / "state" / "heartbeat"
        sent = self.heartbeat()
        self.sink.ping_status.extend((503, 503, 200))
        failed = self.heartbeat()
        self.assertEqual(failed["last_sent"], sent["last_sent"])
        self.assertEqual(failed["last_attempt"]["delivery"], "server_error")
        self.assertEqual(len(self.sink.pings), 3)
        self.assertEqual(len(self.sink.ping_status), 1)
        self.sink.ping_status.clear()
        self.sink.ping_status.append(302)
        rejected = self.heartbeat()
        self.assertEqual(rejected["last_attempt"]["delivery"], "http_error")
        self.assertEqual(len(self.sink.pings), 4)
        with patch.object(
            operator, "_office_origin", return_value=OFFICE_ORIGIN
        ):
            code, report = self.call_cli(
                "doctor", "--heartbeat-only", heartbeat=self.config.to_dict()
            )
        self.assertEqual(code, 0)
        self.assertEqual(
            report["heartbeat"]["host"], runner.delivery_status(self.receipts)
        )

    def test_2xx_requires_provider_acknowledgment_before_updating_last_sent(
        self,
    ):
        sent = self.heartbeat()
        self.website.health_status = 503
        for reply in (
            b"OK (not found)",
            b"OK (rate limited)",
            b"",
            b"OK" + b" " * 65536,
        ):
            with self.subTest(length=len(reply)):
                self.sink.ping_replies.append(reply)
                rejected = self.heartbeat()
                self.assertEqual(rejected["last_sent"], sent["last_sent"])
                self.assertEqual(
                    rejected["last_attempt"]["delivery"], "response_rejected"
                )
        self.assertEqual(len(self.sink.pings), 5)

    def test_frontend_rejects_missing_empty_or_wrong_type_assets(self):
        for response in (
            (404, b"missing", "application/javascript"),
            (200, b"", "application/javascript"),
            (200, HOME, "text/html"),
        ):
            with self.subTest(response=response):
                self.website.javascript = response
                result = self.heartbeat()
                self.assertEqual(
                    result["last_sent"]["code"], "homepage_failed"
                )
                self.assertTrue(self.sink.pings[-1][0].endswith("/fail"))
        self.website.get_paths.clear()
        self.assertEqual(
            self.heartbeat(homepage=False)["last_sent"]["code"], "ok"
        )
        self.assertEqual(self.website.get_paths, ["/healthz"])

    def test_frontend_reports_failure_for_a_truncated_asset(self):
        self.website.content_lengths["/assets/app.js"] = 100

        result = self.heartbeat()

        self.assertEqual(result["last_sent"]["status"], "fail")
        self.assertEqual(result["last_sent"]["code"], "homepage_failed")
        self.assertTrue(self.sink.pings[-1][0].endswith("/fail"))

    def test_first_run_and_lost_state_root_rebuild_before_probing(self):
        self.receipts = self.root / "state" / "heartbeat"
        self.website.health_status = 503
        for _ in range(2):
            result = self.heartbeat()
            self.assertEqual(result["last_sent"]["code"], "health_failed")
            self.assertEqual(stat.S_IMODE(self.receipts.stat().st_mode), 0o700)
            self.assertEqual(
                stat.S_IMODE(self.receipts.parent.stat().st_mode), 0o700
            )
            shutil.rmtree(self.receipts.parent)
        self.assertEqual(len(self.sink.pings), 2)

    def test_locked_run_host_has_a_fixed_busy_code_and_skips_probe(self):
        root = self.root / "state" / "heartbeat"
        root.mkdir(parents=True, mode=0o700)
        root.parent.chmod(0o700)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with patch.object(runner, "_probe_code", side_effect=AssertionError):
            exit_code, failure = self.call_cli(
                "heartbeat", "run-host", heartbeat=self.config.to_dict()
            )
        self.assertEqual(exit_code, 1)
        self.assertEqual(failure["error_code"], "heartbeat_busy")
        self.assertFalse(self.sink.pings)

    def test_unsafe_state_sends_fail_without_writing_through_symlink(self):
        other = self.root / "foreign"
        other.mkdir(mode=0o700)
        self.receipts.symlink_to(other, target_is_directory=True)
        result = self.heartbeat()
        self.assertEqual(
            result["last_attempt"]["code"], "heartbeat_state_unavailable"
        )
        self.assertEqual(result["last_attempt"]["delivery"], "delivered")
        self.assertTrue(self.sink.pings[-1][0].endswith("/fail"))
        self.assertEqual(list(other.iterdir()), [])

    def test_dns_error_never_exposes_the_resolver_exception(self):
        worker = runner.host_worker()
        worker[-2] = (
            repository_root()
            / "tests/operations/fixtures/fail_external_dns.py"
        ).read_text(encoding="utf-8") + worker[-2]
        failed = self.heartbeat(worker=worker, url=URLS["host"])
        self.assertEqual(failed["last_attempt"]["delivery"], "dns_error")
        self.assertIsNone(failed["last_sent"])
        self.assertFalse(self.sink.pings)
        with patch.object(
            runner.socket,
            "getaddrinfo",
            side_effect=runner.socket.gaierror(URLS["host"]),
        ):
            code = runner._network_call(
                {
                    "action": "ping",
                    "url": URLS["host"],
                    "code": "ok",
                    "timeout": 1,
                }
            )
        self.assertEqual(code, "dns_error")
        self.assert_sanitized(code)


class HeartbeatInstallationTests(HeartbeatFixtures):
    def test_host_timer_install_disable_and_remove_only_owned_units(self):
        home_config = self.root / ".config"
        unit_dir = home_config / "systemd/user"
        unit_dir.mkdir(parents=True)
        other = unit_dir / "someone-else.timer"
        other.write_text("another operator's timer")
        file_path = self.root / 'product $with% "spaces".json'
        heartbeat = self.config
        configuration = SimpleNamespace(
            heartbeat=heartbeat, state_root=self.root / "state"
        )
        with patch.object(Path, "home", return_value=self.root):
            with patch.object(units, "_systemctl") as systemctl:
                operator._host("install", configuration, file_path, heartbeat)
                timer = unit_dir / (units.HOST_UNIT + ".timer")
                service = unit_dir / (units.HOST_UNIT + ".service")
                timer_text, service_text = (
                    timer.read_text(),
                    service.read_text(),
                )
                self.assertEqual(
                    systemctl.call_args_list,
                    [
                        call("daemon-reload"),
                        call("enable", "--now", timer.name),
                    ],
                )
                operator._host("disable", configuration, file_path, heartbeat)
                self.assertTrue(timer.exists())
                operator._host("remove", configuration, file_path, heartbeat)
        self.assertFalse(timer.exists())
        self.assertFalse(service.exists())
        self.assertTrue(other.exists())
        self.assertNotIn(other.name, repr(systemctl.call_args_list))
        self.assertIn("OnUnitActiveSec=300s", timer_text)
        self.assertIn("WantedBy=timers.target", timer_text)
        self.assertIn("TimeoutStartSec=20s", service_text)
        self.assertIn(
            "Description=Depositar AI heartbeat (depositar-host)", service_text
        )
        self.assertIn("KillMode=control-group", service_text)
        self.assertIn("LimitCORE=0", service_text)
        self.assertIn(r"product $$with%% \"spaces\".json", service_text)
        self.assert_sanitized(
            timer_text, service_text, systemctl.call_args_list
        )

    def test_install_host_initializes_and_verifies_private_state(self):
        product = SimpleNamespace(state_root=self.root / "state")
        receipt_root = product.state_root / "heartbeat"
        with patch.object(Path, "home", return_value=self.root):
            with patch.object(units, "_systemctl") as systemctl:
                operator._host(
                    "install", product, self.root / "product.json", self.config
                )
                systemctl.assert_any_call(
                    "enable", "--now", units.HOST_UNIT + ".timer"
                )
                self.assertEqual(
                    stat.S_IMODE(receipt_root.stat().st_mode), 0o700
                )
                receipt_root.chmod(0o755)
                systemctl.reset_mock()
                with self.assertRaisesRegex(
                    ValueError, "heartbeat_install_failed"
                ):
                    operator._host(
                        "install",
                        product,
                        self.root / "product.json",
                        self.config,
                    )
                systemctl.assert_not_called()

    def test_foreign_same_name_aborts_before_any_systemctl_call(self):
        root = self.root / "systemd/user"
        root.mkdir(parents=True)
        foreign = root / (units.HOST_UNIT + ".service")
        foreign.write_text("unrelated")
        with patch.object(units, "_systemctl") as systemctl:
            with self.assertRaisesRegex(ValueError, "heartbeat_unit_conflict"):
                units.configure("remove", self.root, units.HOST_UNIT)
        systemctl.assert_not_called()
        self.assertEqual(foreign.read_text(), "unrelated")

    def test_office_uses_pinned_ssh_and_sends_only_the_office_secret_on_stdin(
        self,
    ):
        product = SimpleNamespace(
            heartbeat=self.config,
            native_public_entry=SimpleNamespace(origin=OFFICE_ORIGIN),
        )
        options = SimpleNamespace(
            heartbeat_action="install-office-vm",
            ssh_target="office-edge",
            office_ca=None,
        )
        with patch.object(operator.subprocess, "run") as ssh:
            result = operator.command(product, options)
        self.assertEqual(result["status"], "installed")
        argv = ssh.call_args.args[0]
        payload = strict_json(ssh.call_args.kwargs["input"])
        self.assertEqual(payload["interval_seconds"], 300)
        self.assertEqual(payload["timeout_seconds"], 20)
        self.assertEqual(payload["name"], "depositar-office-vm")
        self.assert_sanitized(argv, result)
        self.assertIn("StrictHostKeyChecking=yes", argv)
        self.assertIn("ClearAllForwardings=yes", argv)
        self.assertEqual(argv[-2], "office-edge")
        self.assertEqual(ssh.call_args.kwargs["stderr"], subprocess.DEVNULL)
        self.assertNotIn(HOST_ID, repr(b64decode(payload["urls.json"])))
        self.assertEqual(
            strict_json(b64decode(payload["urls.json"])),
            {
                "office_vm": URLS["office_vm"],
            },
        )
        self.assert_sanitized(
            b64decode(payload["probe.json"]),
            b64decode(payload["heartbeat.pyz"]),
        )

    def test_office_installer_and_bundle_run_without_checkout(self):
        home = self.root / "home"
        path = home / ".config" / units.VM_ROOT
        product = SimpleNamespace(
            native_public_entry=SimpleNamespace(origin=OFFICE_ORIGIN),
        )
        data = operator._office_payload(product, self.config, None)
        stdin = SimpleNamespace(buffer=io.BytesIO(data))
        with patch.object(Path, "home", return_value=home):
            with patch.object(units, "_systemctl") as systemctl:
                with patch.object(sys, "stdin", stdin):
                    units._office_apply("install")
                self.assertEqual(
                    systemctl.call_args_list[-1],
                    call("enable", "--now", units.VM_UNIT + ".timer"),
                )
                service = (
                    home / f".config/systemd/user/{units.VM_UNIT}.service"
                )
                timer = service.with_suffix(".timer")
                self.assert_sanitized(service.read_text(), timer.read_text())
                self.assertIn("(depositar-office-vm)", service.read_text())
                for name in units.VM_FILES:
                    self.assertEqual(
                        stat.S_IMODE((path / name).stat().st_mode), 0o600
                    )
                result = subprocess.run(
                    [sys.executable, "-ISB", path / "heartbeat.pyz", "status"],
                    cwd=self.root,
                    capture_output=True,
                    timeout=10,
                    check=True,
                )
                self.assertEqual(
                    strict_json(result.stdout), {"state": "no_receipt"}
                )
                self.assert_sanitized(result.stdout, result.stderr)
                self.install_office(data)
                units._office_apply("disable")
                self.assertTrue((path / "urls.json").exists())
                units._office_apply("remove")
        self.assertFalse(service.exists())
        self.assertFalse(timer.exists())
        self.assertFalse(
            any((path / name).exists() for name in units.VM_FILES)
        )

    def test_office_lifecycle_aborts_on_a_foreign_root_or_file(self):
        home = self.root / "home"
        root = home / ".config" / units.VM_ROOT
        root.mkdir(parents=True, mode=0o700)
        product = SimpleNamespace(
            native_public_entry=SimpleNamespace(origin=OFFICE_ORIGIN),
        )
        payload = operator._office_payload(product, self.config, None)
        with patch.object(Path, "home", return_value=home):
            with patch.object(units, "_systemctl") as systemctl:
                foreign = root / "urls.json"
                self.assert_office_collision(payload, foreign)
                systemctl.assert_not_called()
                foreign.unlink()
                root.rmdir()
                self.install_office(payload)
                # A private file in a managed root still needs its own marker.
                systemctl.reset_mock()
                self.assert_office_collision(payload, foreign)
                systemctl.assert_not_called()

    def test_office_reinstall_preserves_operator_timer_link(self):
        home = self.root / "home"
        unit_dir = home / ".config/systemd/user"
        timer = unit_dir / (units.VM_UNIT + ".timer")
        link = unit_dir / "operator.target.wants" / timer.name
        product = SimpleNamespace(
            native_public_entry=SimpleNamespace(origin=OFFICE_ORIGIN),
        )
        payload = operator._office_payload(product, self.config, None)

        def systemctl_effect(*args):
            # systemd disable removes operator links to the disabled unit.
            if args == ("disable", "--now", timer.name):
                link.unlink(missing_ok=True)

        with (
            patch.object(Path, "home", return_value=home),
            patch.object(
                units, "_systemctl", side_effect=systemctl_effect
            ) as systemctl,
        ):
            self.install_office(payload)
            link.parent.mkdir()
            link.symlink_to(timer)
            systemctl.reset_mock()

            self.install_office(payload)

            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(strict=True), timer)
            self.assertEqual(
                systemctl.call_args_list,
                [
                    call("stop", timer.name),
                    call("stop", timer.with_suffix(".service").name),
                    call("daemon-reload"),
                    call("enable", "--now", timer.name),
                ],
            )
            units._office_apply("remove")
            systemctl.assert_any_call("disable", "--now", timer.name)
            self.assertFalse(link.is_symlink())

    def install_office(self, payload):
        stdin = SimpleNamespace(buffer=io.BytesIO(payload))
        with patch.object(sys, "stdin", stdin):
            units._office_apply("install")

    def assert_office_collision(self, payload, path):
        self.write(path, {"owner": "other program"})
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "heartbeat_.*conflict"):
            self.install_office(payload)
        with self.assertRaisesRegex(ValueError, "heartbeat_.*conflict"):
            units._office_apply("remove")
        self.assertEqual(path.read_bytes(), before)

    def test_office_checks_owner_even_when_an_artifact_has_the_marker(self):
        home = self.root / "home"
        root = home / ".config" / units.VM_ROOT
        product = SimpleNamespace(
            native_public_entry=SimpleNamespace(origin=OFFICE_ORIGIN),
        )
        payload = operator._office_payload(product, self.config, None)
        with patch.object(Path, "home", return_value=home):
            with patch.object(units, "_systemctl") as systemctl:
                self.install_office(payload)
                target = root / "urls.json"
                expected = target.read_bytes()
                inode = target.stat().st_ino
                real_fstat = os.fstat

                def foreign_owner(descriptor):
                    info = real_fstat(descriptor)
                    if info.st_ino != inode:
                        return info
                    fields = list(info)
                    fields[4] = info.st_uid + 1
                    return os.stat_result(fields)

                systemctl.reset_mock()
                with patch.object(
                    units.os, "fstat", side_effect=foreign_owner
                ):
                    with self.assertRaisesRegex(
                        ValueError, "heartbeat_unit_conflict"
                    ):
                        self.install_office(payload)
                    with self.assertRaisesRegex(
                        ValueError, "heartbeat_unit_conflict"
                    ):
                        units._office_apply("remove")
                systemctl.assert_not_called()
                self.assertEqual(target.read_bytes(), expected)

    def test_doctor_validates_a_remote_receipt_before_rendering_it(self):
        product = SimpleNamespace(
            heartbeat=self.config,
            native_public_entry=SimpleNamespace(origin=OFFICE_ORIGIN),
            state_root=self.root,
        )
        last_sent = {
            "code": "ok",
            "status": "success",
            "time": "2026-12-08T00:00:00Z",
        }
        payload = {
            "state": "available",
            "last_sent": last_sent,
            "last_attempt": {**last_sent, "delivery": "delivered"},
        }
        with patch.object(
            operator, "_office", return_value=canonical_json(payload)
        ):
            report = operator.heartbeat_report(product, "office-edge")
        self.assertEqual(report["configuration"], "ready")
        self.assertEqual(report["office_vm"]["last_sent"], last_sent)
        payload["last_sent"]["time"] = URLS["office_vm"]
        with patch.object(
            operator, "_office", return_value=canonical_json(payload)
        ):
            report = operator.heartbeat_report(product, "office-edge")
        self.assertEqual(report["office_vm"], {"state": "receipt_unavailable"})
        self.assert_sanitized(report)
