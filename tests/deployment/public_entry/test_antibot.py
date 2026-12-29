"""Policy and runtime boundary checks for the optional anonymous browser
gate.
"""

import gzip
import io
import json
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.error import HTTPError

from depositarai.operations.image_recipes import ANUBIS_IMAGE
from tests.support.public_entry import fixture
from tests.support.public_entry_antibot import (
    INGRESS,
    NETWORK,
    render_antibot,
)

# Set once the check completes, never before it in the rewrite phase.
CHALLENGE_SET = (
    "auth_request_set $depositar_challenge $depositar_challenge_pass;"
)


class AntibotTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-antibot-unit-"
        )
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.config = SimpleNamespace(
            antibot_signing_key_file=root / "signing-key",
            state_root=root,
            native_gateway_tls=root / "tls",
            public_origin="https://public.example.org:9443",
            trusted_proxy_cidrs=("192.0.2.0/24",),
            loopback_port=18084,
            network_subnets={NETWORK: "10.253.250.48/28"},
        )

    def plan(self):
        return render_antibot(self.config, uid=1000, gid=1000)

    def test_healthcheck_passes_the_authority_as_one_wget_argument(self):
        edge = self.plan()["services"]["public-edge"]
        self.assertEqual(
            edge["healthcheck"]["test"],
            [
                "CMD",
                "wget",
                "-q",
                "-O",
                "/dev/null",
                "--header=Host: public.example.org:9443",
                "http://127.0.0.1:8080/_edge_healthz",
            ],
        )

    def test_only_outer_entry_publishes_loopback_and_services_are_bounded(
        self,
    ):
        plan = self.plan()
        self.assertEqual(
            plan["networks"],
            {
                NETWORK: {"internal": True},
                INGRESS: {"driver": "bridge", "internal": False},
            },
        )
        edge = plan["services"]["public-edge"]
        self.assertEqual(edge["networks"][INGRESS], {"gw_priority": 1})
        self.assertEqual(
            plan["services"]["antibot"]["network_mode"], "service:public-edge"
        )
        self.assertNotIn(INGRESS, plan["apisix_overrides"]["add_networks"])
        ports = edge["ports"]
        self.assertEqual(ports[0]["host_ip"], "127.0.0.1")
        self.assertEqual(ports[0]["published"], "18084")
        self.assertNotIn("ports", plan["services"]["antibot"])
        self.assertEqual(plan["services"]["antibot"]["image"], ANUBIS_IMAGE)
        self.assertRegex(ANUBIS_IMAGE, r"v1\.29\.0@sha256:[0-9a-f]{64}$")
        for service in plan["services"].values():
            self.assertEqual(service["runtime"], "runc")
            self.assertEqual(
                service["environment"]["NVIDIA_VISIBLE_DEVICES"], "void"
            )
            self.assertTrue(service["read_only"])
            self.assertLessEqual(service["cpus"], 0.5)
            self.assertNotIn("devices", service)

    def test_challenges_use_memory_with_fixed_signing_key_and_private_metrics(
        self,
    ):
        plan = self.plan()
        policy = json.loads(plan["assets"]["antibot-policy.yaml"])
        self.assertEqual(policy["store"], {"backend": "memory"})
        self.assertEqual(plan["services"]["antibot"]["ulimits"], {"core": 0})
        self.assertEqual(policy["metrics"]["bind"], "127.0.0.1:9090")
        self.assertFalse(policy["metrics"]["debug"])
        env = plan["services"]["antibot"]["environment"]
        self.assertEqual(env["JWT_RESTRICTION_HEADER"], "X-Real-IP")
        self.assertEqual(env["REDIRECT_DOMAINS"], "public.example.org:9443")
        self.assertEqual(env["COOKIE_SECURE"], "true")
        self.assertEqual(env["COOKIE_HTTP_ONLY"], "true")
        self.assertEqual(env["COOKIE_EXPIRATION_TIME"], "24h")
        # The policy's loopback listener takes precedence over this fallback.
        self.assertEqual(env["METRICS_BIND"], ":9090")
        mounts = plan["services"]["antibot"]["volumes"]
        self.assertTrue(all(v["read_only"] for v in mounts))
        self.assertEqual(plan["state_directories"], ["antibot-data"])
        self.assertNotIn("ED25519_PRIVATE_KEY_HEX", env)

    def test_no_user_agent_or_api_allowlist_can_skip_required_challenge(self):
        plan = self.plan()
        policy = json.loads(plan["assets"]["antibot-policy.yaml"])
        self.assertEqual(policy["status_codes"]["CHALLENGE"], 403)
        self.assertEqual(
            [bot["action"] for bot in policy["bots"]], ["WEIGH", "WEIGH"]
        )
        self.assertEqual(
            [threshold["action"] for threshold in policy["thresholds"]],
            ["CHALLENGE", "CHALLENGE"],
        )
        self.assertEqual(
            [threshold["expression"] for threshold in policy["thresholds"]],
            ["weight >= 1", "true"],
        )
        self.assertEqual(
            [threshold["challenge"] for threshold in policy["thresholds"]],
            [
                {"algorithm": "fast", "difficulty": 5},
                {"algorithm": "fast", "difficulty": 4},
            ],
        )
        nginx = plan["assets"]["antibot-nginx.conf"]
        self.assertIn("auth_request /_antibot_check;", nginx)
        self.assertIn(
            '"code":"challenge_required","verification_path":"/verify"', nginx
        )
        self.assertIn("error_page 401 403 = @challenge_required;", nginx)
        self.assertIn(
            "location = /_antibot_check {\n            internal;", nginx
        )
        self.assertIn("proxy_pass_request_body off;", nginx)
        self.assertIn(r"~^[^:]+:/\.within\.website/ @not_found;", nginx)
        self.assertIn(
            r"/\.within\.website/x/cmd/anubis/api/pass-challenge$",
            nginx,
        )

    def test_raw_headers_are_checked_before_the_allowlist_rebuilds_them(self):
        plan = self.plan()
        config = plan["assets"]["antibot-nginx.conf"]
        script = plan["assets"]["antibot-request.js"]
        self.assertIn("js_set $entry_invalid_headers entry.invalid;", config)
        self.assertLess(
            config.index("if ($entry_invalid_headers = 1) { return 400; }"),
            config.index("proxy_pass_request_headers off;"),
        )
        self.assertIn("request.rawHeadersIn", script)
        self.assertIn('"content-type"', script)
        self.assertNotIn("wasm", config)

    def test_fixed_verification_redirect_never_replays_cookie_as_api_post(
        self,
    ):
        nginx = self.plan()["assets"]["antibot-nginx.conf"]
        verify = nginx.split("location @verify {", 1)[1].split(
            "\n        }", 1
        )[0]
        self.assertIn(
            "proxy_pass $antibot/?redir=$entry_verify_target;", verify
        )
        self.assertNotIn("$args", verify)
        self.assertNotIn("$request_body", verify)
        self.assertNotIn("location = /auth/", nginx)
        self.assertIn("GET @verify;", nginx)
        self.assertIn("location @gateway { proxy_pass $gateway; }", nginx)
        self.assertIn(
            "~^POST:/api/(?:session|turn|overview|interactions)$ @search;",
            nginx,
        )
        self.assertIn(
            "~^[^:]+:/api/(?:turn|overview|interactions)$ "
            "@method_not_allowed;",
            nginx,
        )

    def test_method_refusals_advertise_only_the_route_methods(self):
        nginx = self.plan()["assets"]["antibot-nginx.conf"]
        self.assertIn(
            'map "$status:$uri:$upstream_status" $entry_allow', nginx
        )
        self.assertIn(
            "~^405:/api/(?:turn|overview|interactions):$ POST;", nginx
        )
        self.assertIn("~^405:/(?:verify|\\.within\\.website/.*):$ GET;", nginx)
        self.assertIn("add_header Allow $entry_allow always;", nginx)

    def test_forwarded_identity_replaced_and_gateway_has_no_direct_port(
        self,
    ):
        plan = self.plan()
        nginx = plan["assets"]["antibot-nginx.conf"]
        self.assertIn("set_real_ip_from 192.0.2.0/24;", nginx)
        self.assertIn("proxy_ssl_verify on;", nginx)
        self.assertNotIn("public-entry:9080", nginx)
        self.assertIn("real_ip_header X-Real-IP;", nginx)
        self.assertIn("real_ip_recursive off;", nginx)
        self.assertIn("proxy_set_header X-Forwarded-Proto https;", nginx)
        self.assertIn("proxy_hide_header X-Depositar-Admission;", nginx)
        self.assertIn("proxy_set_header X-Real-IP $remote_addr;", nginx)
        self.assertIn("proxy_pass_request_headers off;", nginx)
        self.assertNotIn("proxy_set_header X-Forwarded-For ", nginx)
        self.assertNotIn("proxy_set_header X-Anubis-Status ", nginx)
        locations = nginx.split("        location ", 1)[1]
        self.assertNotIn("proxy_set_header ", locations)
        self.assertNotIn("@@", nginx)
        overrides = plan["apisix_overrides"]
        self.assertEqual(overrides["add_networks"], [NETWORK])

    def test_the_browser_name_has_a_limit_of_its_own(self):
        nginx = self.plan()["assets"]["antibot-nginx.conf"]
        self.assertIn("proxy_set_header User-Agent $entry_user_agent;", nginx)
        block = nginx.split("map $http_user_agent $entry_user_agent {", 1)[1]
        pattern = re.search(r'"~(.+)" \$1;', block)[1]
        for name, kept in (
            ("", 0),
            ("a", 1),
            ("é" * 128, 256),
            ("<" * 8000, 256),
        ):
            found = re.match(pattern.encode(), name.encode(), re.DOTALL)
            self.assertEqual(len(found[1]) if found else 0, kept)

    def test_upload_timeout_keeps_its_status(self):
        errors = self.plan()["assets"]["antibot-errors.conf"]
        directives = set(map(str.strip, errors.splitlines()))
        self.assertIn("error_page 408 = @request_timeout;", directives)
        self.assertIn("error_page 429 = @rate_limited;", directives)

    def test_local_rate_limit_keeps_server_response_headers(self):
        nginx = self.plan()["assets"]["antibot-nginx.conf"]
        self.assertIn(
            "add_header Retry-After $entry_retry_after always;", nginx
        )
        block = nginx.split("location @rate_limited {", 1)[1].split(
            "\n        }", 1
        )[0]
        self.assertIn("set $entry_retry_after 5;", block)
        self.assertIn('"503:" 60;', nginx)
        self.assertEqual(nginx.count("add_header Retry-After "), 1)
        self.assertIn('"retry_after_seconds":$entry_retry_after', block)
        self.assertNotIn("add_header", block)

    def test_public_http_budget_leaves_room_for_private_requests(self):
        nginx = self.plan()["assets"]["antibot-nginx.conf"]
        self.assertIn("limit_conn connections_ip 12;", nginx)
        self.assertIn("@search $binary_remote_addr;", nginx)
        self.assertIn("limit_req zone=expensive_ip burst=6 nodelay;", nginx)
        self.assertIn(
            "limit_req_zone $binary_remote_addr zone=entry_ip:1m rate=20r/s;",
            nginx,
        )
        self.assertIn("limit_conn connections_global 16;", nginx)
        self.assertIn("limit_conn file_connections 12;", nginx)
        self.assertIn("large_client_header_buffers 2 8k;", nginx)

    def test_the_catalog_file_has_limits_of_its_own(self):
        nginx = self.plan()["assets"]["antibot-nginx.conf"]
        self.assertIn(
            "limit_req_zone $binary_remote_addr zone=catalog_ip:1m rate=2r/m;",
            nginx,
        )
        block = nginx.split("location = /catalog.sqlite.gz {", 1)[1]
        block = block.split("\n        }", 1)[0]
        self.assertIn("limit_req zone=catalog_ip burst=2 nodelay;", block)
        self.assertIn("limit_conn catalog_downloads_ip 1;", block)
        self.assertIn("limit_conn catalog_downloads 4;", block)

    def test_only_verified_challenges_reach_the_gateway(self):
        nginx = self.plan()["assets"]["antibot-nginx.conf"]
        # Every proxied request names a challenge, empty unless a check
        # passed in that location; a browser's own copy is overwritten.
        self.assertIn(
            "        set $depositar_challenge '';\n"
            "        proxy_set_header X-Depositar-Challenge "
            "$depositar_challenge;",
            nginx,
        )
        self.assertNotIn("proxy_set_header X-Depositar-Client-Network ", nginx)
        block = nginx.split("location @search {", 1)[1].split(
            "\n        }", 1
        )[0]
        self.assertIn("auth_request /_antibot_check;", block)
        self.assertIn("error_page 401 403 = @challenge_required;", block)
        self.assertIn(CHALLENGE_SET, block)
        self.assertNotIn("@@", nginx)

    def test_anonymous_access_takes_a_challenge_when_one_passed(self):
        nginx = self.plan()["assets"]["antibot-nginx.conf"]
        self.assertNotIn("@@", nginx)
        access = nginx.split("location @access {", 1)[1].split(
            "\n        }", 1
        )[0]
        self.assertIn("auth_request /_antibot_check;", access)
        self.assertIn(
            "error_page 401 403 = @access_without_challenge;", access
        )
        self.assertIn(
            CHALLENGE_SET,
            access,
        )
        fallback = nginx.split("location @access_without_challenge {", 1)[
            1
        ].split("\n        }", 1)[0]
        # The value set before a failed check must not survive the redirect.
        self.assertIn("set $depositar_challenge '';", fallback)
        self.assertIn("proxy_pass $gateway;", fallback)


class AntibotProbeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-antibot-probe-"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.jar = mock.Mock(filename=str(self.root / "browser.cookies"))
        self.opener = mock.Mock()
        self.output = io.StringIO()
        self.challenge = {
            "challenge": {"id": "fixture-challenge", "randomData": "fixture"},
            "rules": {"difficulty": 1},
        }

    def verify(self, challenge, *, status=403, compressed=False):
        raw = (
            '<html><script id="anubis_challenge">'
            + json.dumps(challenge)
            + "</script></html>"
        ).encode()
        headers = {"Content-Encoding": "gzip"} if compressed else {}
        initial = HTTPError(
            fixture.ORIGIN + "/verify",
            status,
            "fixture",
            headers,
            io.BytesIO(gzip.compress(raw) if compressed else raw),
        )
        completed = io.BytesIO(b"fixture home")
        completed.status = 200
        completed.headers = {"X-Request-ID": "a1" * 16}
        self.opener.open.side_effect = [initial, completed]
        with (
            mock.patch.object(
                fixture, "MozillaCookieJar", return_value=self.jar
            ),
            mock.patch.object(fixture.ssl, "create_default_context"),
            mock.patch.object(
                fixture, "build_opener", return_value=self.opener
            ),
            redirect_stdout(self.output),
        ):
            fixture.probe("verify", "fixture", self.root)

    def test_gzip_challenge_is_requested_decoded_and_solved(self):
        self.verify(self.challenge, compressed=True)
        self.assertEqual(
            json.loads(self.output.getvalue()),
            {"status": 200, "request_id": "a1" * 16},
        )
        requests = [call.args[0] for call in self.opener.open.call_args_list]
        self.assertEqual(len(requests), 2)
        for request in requests:
            self.assertEqual(request.get_header("Accept-encoding"), "gzip")
        self.assertEqual(requests[0].full_url, fixture.ORIGIN + "/verify")
        self.assertIn("/pass-challenge?", requests[1].full_url)
        self.jar.save.assert_called_once_with(
            ignore_discard=True, ignore_expires=True
        )

    def test_nonchallenge_status_never_becomes_verified_success(self):
        for status in (200, 429, 500, 503):
            with (
                self.subTest(status=status),
                self.assertRaisesRegex(
                    ValueError, "fixture expected fresh Anubis challenge"
                ),
            ):
                self.verify(self.challenge, status=status)
        self.jar.save.assert_not_called()
        self.assertEqual(self.output.getvalue(), "")

    def test_null_or_malformed_challenge_html_is_rejected(self):
        for challenge in (
            None,
            [],
            {},
            {**self.challenge, "challenge": None},
            {**self.challenge, "rules": None},
            {**self.challenge, "rules": []},
        ):
            with (
                self.subTest(challenge=challenge),
                self.assertRaisesRegex(
                    ValueError, "fixture expected bounded Anubis challenge"
                ),
            ):
                self.verify(challenge, compressed=True)
        self.jar.save.assert_not_called()
        self.assertEqual(self.output.getvalue(), "")

    def test_invalid_difficulty_is_rejected_before_solving(self):
        for difficulty in (None, True, "2", 0, 5):
            with (
                self.subTest(difficulty=difficulty),
                self.assertRaisesRegex(
                    ValueError, "fixture challenge difficulty exceeded"
                ),
            ):
                self.verify(
                    {**self.challenge, "rules": {"difficulty": difficulty}}
                )
        self.jar.save.assert_not_called()
        self.assertEqual(self.output.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
