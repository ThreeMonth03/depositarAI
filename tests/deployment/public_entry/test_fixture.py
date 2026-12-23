"""CPU contract oracles for the disposable public-entry fixture."""

import ast
import copy
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stdout
from dataclasses import replace
from http.client import HTTPMessage
from http.cookiejar import Cookie, MozillaCookieJar
from ipaddress import IPv4Network
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from depositarai.api.conversation.app import create_app
from depositarai.api.conversation.turn_replies import TurnResponse
from depositarai.operations.deployment.public_entry import profile
from tests.integration.public_entry.entry_fixture import (
    isolate_entry,
    stage_entry,
    with_redis_acl_user,
)
from tests.support.asgi_client import ASGITestClient
from tests.support.public_entry import fixture
from tests.support.public_entry_compose import render_public_entry


class Response(io.BytesIO):
    def __init__(self, raw, status=200):
        super().__init__(raw)
        self.status = status
        self.headers = HTTPMessage()
        self.bounds = []

    def read(self, size=-1):
        self.bounds.append(size)
        return super().read(size)


class FixtureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="depositar-fixture-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_backend_reply_matches_the_turn_contract(self):
        reply = TurnResponse.model_validate(fixture.TURN_REPLY)
        self.assertEqual("fixture", reply.state.topic)

    def test_audit_api_answers_a_second_turn(self):
        # The quota probe sends it to use up the guest's turns.
        key = self.root / "api-key"
        key.write_text(fixture.API_KEY)
        key.chmod(0o600)
        with mock.patch(
            "depositarai.api.conversation.app.create_app",
            lambda settings, backend: create_app(
                replace(settings, key_file=key), backend
            ),
        ):
            client = ASGITestClient(fixture.audit_api())
        self.addCleanup(client.close)
        state = {}
        for _ in range(2):
            reply = client.post(
                "/v1/turn",
                headers={"Authorization": "Bearer " + fixture.API_KEY},
                json={"query": "synthetic_audit_query", **state},
            ).json()
            self.assertEqual("ok", reply["status"], reply)
            state = {"state": reply["state"]}

    def test_runtime_materializes_the_retained_admission_assets(self):
        raw = {
            "schema_version": 1,
            "state_root": str(self.root),
            "public_origin": "https://depositarai.test",
            "trusted_proxy_cidrs": ["127.0.0.2/32"],
            "antibot_enabled": True,
            "network_subnets": {
                role: str(subnet)
                for role, subnet in zip(
                    ("website", "quota", "outbound", "antibot-gateway"),
                    IPv4Network(
                        (profile.PRIVATE_IPV4[0].network_address, 26)
                    ).subnets(new_prefix=28),
                )
            },
        }
        for key in (
            "edge_secret_file",
            "redis_password_file",
            "guest_session_secret_file",
            "antibot_signing_key_file",
        ):
            path = self.root / key
            path.touch(mode=0o600)
            path.write_text("a" * 64 + "\n")
            raw[key] = str(path)
        config = profile.validate_public_entry_config(raw)
        expected = render_public_entry(config)
        composition = stage_entry(config)
        self.assertEqual(expected["compose"], composition)
        directory = self.root / "public-entry"
        for name, asset in expected["assets"].items():
            with self.subTest(asset=name):
                file = directory / name
                self.assertEqual(asset.encode(), file.read_bytes())
                self.assertEqual(0o600, file.stat().st_mode & 0o777)
        for name in expected["state_directories"]:
            self.assertEqual(0o700, (directory / name).stat().st_mode & 0o777)
        self.assertFalse((directory / "compose.json").exists())

        services = isolate_entry(composition)
        for name in ("public-entry", "public-edge"):
            self.assertNotIn("ports", services[name])

        script = (directory / "redis-start.sh").read_text()
        diagnostic = "user fixture-storage on #%s ~fixture-storage -@all +get"
        extended = with_redis_acl_user(script, diagnostic)
        command = f"printf '{diagnostic}\\n' \"$digest\" >> /tmp/users.acl\n"
        self.assertIn(command + "unset password digest\n", extended)
        self.assertEqual(script, extended.replace(command, ""))
        with self.assertRaisesRegex(AssertionError, "ACL initialization"):
            with_redis_acl_user("changed startup", diagnostic)

    def provider(self):
        events = []
        servers = []

        def server(address, handler):
            events.append(("listener", address))
            original_socket = object()
            value = SimpleNamespace(
                handler=handler,
                socket=original_socket,
                original_socket=original_socket,
                serve_forever=lambda: events.append(("serve", address)),
            )
            servers.append(value)
            return value

        with mock.patch.object(
            fixture, "ThreadingHTTPServer", side_effect=server
        ):
            fixture.serve(self.root)
        self.assertEqual(
            events,
            [("listener", ("0.0.0.0", 8000)), ("serve", ("0.0.0.0", 8000))],
        )
        return servers[0].handler

    def request(self, handler, method, path, headers=None, raw=b""):
        value = object.__new__(handler)
        value.path = path
        value.headers = dict(headers or {})
        value.rfile = Response(raw)
        value.reply = mock.Mock(side_effect=lambda *args: args)
        result = getattr(value, "do_" + method)()
        return result, value

    def test_http_routes_keep_shared_state_and_protocol_projection(self):
        handler = self.provider()
        result, _ = self.request(handler, "GET", "/v1/version?observed=1")
        self.assertEqual(result, (401, {"error": "invalid_api_key"}))
        result, _ = self.request(handler, "GET", "/__version_calls?read=1")
        self.assertEqual(
            result,
            (
                200,
                {
                    "requests": [
                        {"method": "GET", "path": "/v1/version", "status": 401}
                    ]
                },
            ),
        )
        auth = {"Authorization": "Bearer " + fixture.API_KEY}
        result, _ = self.request(handler, "GET", "/v1/version", auth)
        self.assertEqual(
            result,
            (
                200,
                {
                    "revision": "a" * 40,
                    "catalog_manifest_sha256": "b" * 64,
                },
            ),
        )
        (self.root / "backend-version.json").write_text('{"override":true}')
        result, _ = self.request(handler, "GET", "/v1/version", auth)
        self.assertEqual(result, (200, {"override": True}))
        self.assertEqual(
            self.request(handler, "POST", "/v1/turn")[0],
            (401, {"error": "invalid_api_key"}),
        )
        result, _ = self.request(handler, "POST", "/v1/turn", auth)
        self.assertEqual(result[0], 200)
        self.assertEqual(
            result[1]["state"],
            {"topic": "fixture", "time": None, "formats": None},
        )
        self.assertEqual(
            self.request(handler, "GET", "/__calls")[0], (200, {"calls": 1})
        )
        # A busy API never runs or counts the turn.
        (self.root / "turn-busy").touch()
        result, _ = self.request(handler, "POST", "/v1/turn", auth)
        self.assertEqual(
            result,
            (429, {"error": {"code": "busy"}}, [("Retry-After", "1")]),
        )
        self.assertEqual(
            self.request(handler, "GET", "/__calls")[0], (200, {"calls": 1})
        )
        (self.root / "turn-busy").unlink()
        for method, path in [
            ("GET", "/missing"),
            ("POST", "/v1/turn?x=1"),
        ]:
            self.assertEqual(self.request(handler, method, path)[0], (404, {}))

    def test_post_body_bound_is_checked_before_reading(self):
        handler = self.provider()
        for length, expected in [("4097", (413, {})), ("bad", ValueError)]:
            with self.subTest(length=length):
                value = object.__new__(handler)
                value.path = "/v1/turn"
                value.headers = {"Content-Length": length}
                value.rfile = mock.Mock()
                value.reply = mock.Mock(side_effect=lambda *args: args)
                if expected is ValueError:
                    with self.assertRaises(ValueError):
                        value.do_POST()
                else:
                    self.assertEqual(value.do_POST(), expected)
                value.rfile.read.assert_not_called()

    def test_burst_snapshots_precede_workers_and_keep_bounds_and_projection(
        self,
    ):
        loaded, jars, outgoing, responses, events = [], [], [], [], []

        def jar_factory(filename=None):
            jar = MozillaCookieJar(filename)
            cookie = Cookie(
                0,
                "session",
                "private-cookie",
                None,
                False,
                "public.test",
                False,
                False,
                "/",
                True,
                True,
                None,
                True,
                None,
                None,
                {},
                False,
            )
            jar.load = mock.Mock(
                side_effect=lambda **_k: (
                    loaded.append(filename),
                    jar.set_cookie(cookie),
                )
            )
            jar.save = mock.Mock(side_effect=AssertionError("worker write"))
            jars.append(jar)
            return jar

        barrier = mock.Mock()
        barrier.wait.side_effect = lambda **k: events.append(("barrier", k))

        def opener_factory(*_handlers):
            opener = mock.Mock()

            def opened(request, timeout):
                self.assertEqual(len(loaded), 2)
                events.append(("open", timeout))
                outgoing.append(request)
                raw = [b'{"error":{"code":"quota"}}', b"\xff", b"[]"][
                    len(outgoing) - 1
                ]
                response = Response(raw, 429 if len(outgoing) == 1 else 200)
                responses.append(response)
                if response.status == 429:
                    raise fixture.HTTPError(
                        request.full_url, 429, "fixture", {}, response
                    )
                return response

            opener.open.side_effect = opened
            return opener

        workers = mock.MagicMock()
        workers.__enter__.return_value = workers
        workers.map.side_effect = lambda fn, items: list(map(fn, items))
        payload = {
            "action": "turn",
            "requests": [
                {"account": "alice", "payload": {"i": 0}},
                {"account": "bob", "payload": {"i": 1}},
                {"account": "alice", "payload": {"i": 2}},
            ],
        }
        with (
            mock.patch.object(
                fixture, "MozillaCookieJar", side_effect=jar_factory
            ),
            mock.patch.object(
                fixture.Path,
                "read_text",
                return_value='{"token":"private-token"}',
            ),
            mock.patch.object(fixture.ssl, "create_default_context"),
            mock.patch.object(fixture, "HTTPSHandler"),
            mock.patch.object(
                fixture, "build_opener", side_effect=opener_factory
            ),
            mock.patch.object(
                fixture.threading, "Barrier", return_value=barrier
            ) as barriers,
            mock.patch.object(
                fixture, "ThreadPoolExecutor", return_value=workers
            ) as pool,
        ):
            result = fixture.burst(self.root, payload)
            self.assertEqual(
                result,
                {
                    "results": [
                        {"account": "alice", "status": 429, "code": "quota"},
                        {"account": "bob", "status": 200, "code": None},
                        {"account": "alice", "status": 200, "code": None},
                    ]
                },
            )
            barriers.assert_called_once_with(3)
            pool.assert_called_once_with(max_workers=3)
            self.assertIs(workers.map.call_args.args[1], payload["requests"])
            self.assertEqual(
                loaded, ["/tmp/alice.cookies", "/tmp/bob.cookies"]
            )
            self.assertEqual(
                events, [("barrier", {"timeout": 5}), ("open", 10)] * 3
            )
            self.assertEqual([r.bounds for r in responses], [[16384]] * 3)
            self.assertEqual(
                [json.loads(r.data) for r in outgoing],
                [{"i": 0}, {"i": 1}, {"i": 2}],
            )
            self.assertEqual(
                [r.full_url for r in outgoing],
                [fixture.ORIGIN + "/api/turn"] * 3,
            )
            self.assertEqual(
                [r.get_header("Authorization") for r in outgoing],
                ["Bearer private-token"] * 3,
            )
            self.assertEqual(len(jars), 5)
            self.assertIsNot(next(iter(jars[0])), next(iter(jars[2])))
            self.assertEqual([c.value for c in jars[2]], ["private-cookie"])
            loaded.clear()
            for count in (0, 13):
                with self.assertRaisesRegex(ValueError, "one through twelve"):
                    fixture.burst(
                        self.root, {"action": "turn", "requests": [{}] * count}
                    )
            self.assertEqual(loaded, [])
            with self.assertRaisesRegex(ValueError, "invalid bounded burst"):
                fixture.burst(
                    self.root,
                    {
                        "action": "turn",
                        "requests": [payload["requests"][0], {}],
                    },
                )
            self.assertEqual(loaded, ["/tmp/alice.cookies"])
            self.assertNotIn("private-", json.dumps(result))

    def test_probe_persistence_redaction_and_request_shaping(self):
        cookie = Cookie(
            0,
            "fixture",
            "private-cookie",
            None,
            False,
            "public.test",
            False,
            False,
            "/",
            True,
            True,
            None,
            True,
            None,
            None,
            {"HttpOnly": None, "SameSite": "Lax"},
            False,
        )
        other = copy.copy(cookie)
        other.domain = "other.test"
        cases = [
            ("session", {}, "/api/session", "POST", None, 200),
            ("session", {}, "/api/session", "POST", None, 503),
            (
                "turn",
                {"query": "fixture"},
                "/api/turn",
                "POST",
                "Bearer owned",
                200,
            ),
            ("health", None, "/healthz", "GET", None, 200),
            ("access", None, "/api/access", "GET", None, 200),
            (
                "counter",
                None,
                "http://conversation-api:8000/__calls",
                "GET",
                None,
                200,
            ),
            ("session-status", {}, "/api/session", "GET", "Bearer owned", 200),
            (
                "session-withdraw",
                {},
                "/api/session",
                "PATCH",
                "Bearer owned",
                200,
            ),
            (
                "session-delete",
                {},
                "/api/session",
                "DELETE",
                "Bearer owned",
                200,
            ),
            (
                "path",
                {"path": "/api/turn?test=1", "method": "DELETE"},
                "/api/turn?test=1",
                "DELETE",
                "Bearer owned",
                200,
            ),
        ]
        for action, payload, suffix, method, authorization, status in cases:
            with (
                self.subTest(action=action, status=status),
                ExitStack() as stack,
            ):
                events = []
                jar = mock.Mock(filename="/tmp/alice.cookies")
                jar.__iter__ = mock.Mock(
                    side_effect=lambda: (
                        events.append("flags") or iter([cookie, other])
                    )
                )
                jar.save.side_effect = lambda **_k: events.append("jar-save")
                response = Response(
                    b'{"token":"private-token","answer":"ok"}', status
                )
                opener = mock.Mock()
                opener.open.return_value = response
                if status == 503:
                    response.headers["Retry-After"] = "2"
                    opener.open.side_effect = fixture.HTTPError(
                        fixture.ORIGIN,
                        503,
                        "fixture",
                        response.headers,
                        response,
                    )
                stack.enter_context(
                    mock.patch.object(
                        fixture, "MozillaCookieJar", return_value=jar
                    )
                )
                stack.enter_context(
                    mock.patch.object(fixture.ssl, "create_default_context")
                )
                stack.enter_context(mock.patch.object(fixture, "HTTPSHandler"))
                stack.enter_context(
                    mock.patch.object(
                        fixture, "build_opener", return_value=opener
                    )
                )
                stack.enter_context(
                    mock.patch.object(
                        fixture.Path, "exists", return_value=False
                    )
                )
                stack.enter_context(
                    mock.patch.object(
                        fixture.Path,
                        "read_text",
                        return_value='{"token":"owned"}',
                    )
                )
                write = stack.enter_context(
                    mock.patch.object(
                        fixture.Path,
                        "write_text",
                        side_effect=lambda raw: events.append(
                            ("session-save", json.loads(raw))
                        ),
                    )
                )
                output = io.StringIO()
                with redirect_stdout(output):
                    fixture.probe(action, "alice", self.root, payload)
                self.assertEqual(
                    write.call_count,
                    int(action == "session" and status == 200),
                )
                self.assertEqual(events[-2:], ["jar-save", "flags"])
                self.assertEqual(
                    events[:-2],
                    [
                        (
                            "session-save",
                            {"token": "private-token", "answer": "ok"},
                        )
                    ]
                    if action == "session" and status == 200
                    else [],
                )
                actual = json.loads(output.getvalue())
                self.assertEqual(
                    actual,
                    {
                        "status": status,
                        "value": {"answer": "ok"},
                        "retry_after": ["2"] if status == 503 else [],
                        "cookies": [
                            {
                                "name": "fixture",
                                "secure": True,
                                "path": "/",
                                "domain_specified": False,
                                "http_only": True,
                                "same_site": "Lax",
                            }
                        ],
                    },
                )
                request = opener.open.call_args.args[0]
                self.assertEqual(
                    request.full_url,
                    suffix
                    if suffix.startswith("http:")
                    else fixture.ORIGIN + suffix,
                )
                self.assertEqual(request.method, method)
                self.assertEqual(
                    request.get_header("Authorization"), authorization
                )
                self.assertEqual(opener.open.call_args.kwargs, {"timeout": 10})
                self.assertEqual(response.bounds, [16384])

    def test_challenge_budget_bounds_and_burst_early_return(self):
        output = io.StringIO()
        with (
            mock.patch.object(
                fixture, "burst", return_value={"results": []}
            ) as burst,
            mock.patch.object(fixture, "Path") as path,
            redirect_stdout(output),
        ):
            fixture.probe("burst", "alice", "fixture", {"action": "session"})
        burst.assert_called_once_with("fixture", {"action": "session"})
        path.assert_not_called()
        self.assertEqual(json.loads(output.getvalue()), {"results": []})
        challenge = {
            "challenge": {"id": "test", "randomData": "fixture"},
            "rules": {"difficulty": 1},
        }
        response = Response(
            (
                '<script id="anubis_challenge">'
                + json.dumps(challenge)
                + "</script>"
            ).encode(),
            403,
        )
        jar, opener = mock.Mock(), mock.Mock()
        jar.filename = "/tmp/alice.cookies"
        opener.open.return_value = response
        with (
            mock.patch.object(fixture, "MozillaCookieJar", return_value=jar),
            mock.patch.object(fixture.Path, "exists", return_value=False),
            mock.patch.object(fixture.ssl, "create_default_context"),
            mock.patch.object(fixture, "HTTPSHandler"),
            mock.patch.object(fixture, "build_opener", return_value=opener),
            mock.patch.object(
                fixture, "range", create=True, return_value=range(2)
            ) as nonce_range,
            mock.patch.object(
                fixture.hashlib,
                "sha256",
                return_value=SimpleNamespace(hexdigest=lambda: "f" * 64),
            ),
            self.assertRaisesRegex(
                ValueError, "fixture challenge budget exceeded"
            ),
        ):
            fixture.probe("verify", "alice", self.root)
        nonce_range.assert_called_once_with(1000000)
        self.assertEqual(response.bounds, [128 * 1024])
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_header("Accept-encoding"), "gzip")
        self.assertEqual(opener.open.call_args.kwargs, {"timeout": 10})
        jar.save.assert_not_called()

    def test_namespace_and_cli_use_only_the_new_component(self):
        root = next(
            p
            for p in Path(__file__).resolve().parents
            if (p / "AGENTS.md").is_file()
        )
        self.assertTrue(
            (root / "tests/support/public_entry/fixture.py").is_file()
        )
        self.assertFalse(
            (root / "src/depositarai/tests/public_entry_fixture.py").exists()
        )
        initializer = root / "tests/support/public_entry/__init__.py"
        self.assertTrue(initializer.is_file())
        body = ast.parse(initializer.read_text()).body
        self.assertEqual(len(body), 1)
        self.assertIsInstance(body[0], ast.Expr)
        self.assertIsInstance(body[0].value, ast.Constant)
        self.assertIsInstance(body[0].value.value, str)
        child = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "tests.support.public_entry.fixture",
                "--help",
            ],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(child.returncode, 0, child.stderr)
        self.assertIn("{serve,probe}", child.stdout)
        self.assertIn("--directory", child.stdout)
        self.assertIn("--payload", child.stdout)


if __name__ == "__main__":
    unittest.main()
