"""Public edge admission, private inputs and deployment boundaries."""

import copy
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from search.operations.deployment.public_entry import profile as edge


class PublicEntryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(
            prefix="depositar-public-entry-unit-"
        )
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        self.raw = {
            "schema_version": 1,
            "state_root": str(self.state),
            "public_origin": "https://public.example.org",
            "oidc_issuer": "https://identity.example.org",
            "oidc_discovery": "https://identity.example.org/.well-known/openid-configuration",
            "oidc_client_id": "depositar-public",
        }
        for index, name in enumerate(
            (
                "oidc_client_secret_file",
                "oidc_session_secret_file",
                "edge_secret_file",
                "redis_password_file",
            )
        ):
            path = self.root / name
            path.write_text(
                "fixture-client-secret\n"
                if index == 0
                else str(index) * 64 + "\n"
            )
            path.chmod(0o600)
            self.raw[name] = str(path)
        self.config = edge.validate_public_entry_config(self.raw)

    def plan(self):
        return edge.render_public_entry(self.config)

    def routes(self):
        return {
            route["id"]: route
            for route in self.plan()["apisix_routes"]["routes"]
        }

    def test_private_path_config_loads_and_contains_no_credentials(self):
        path = self.root / "entry.json"
        path.write_text(json.dumps(self.raw))
        path.chmod(0o600)
        self.assertEqual(edge.load_public_entry_config(path), self.config)
        serialized = json.dumps(self.plan())
        self.assertNotIn("fixture-client-secret", serialized)
        self.assertNotIn('"' + "2" * 64 + '"', serialized)
        self.assertIn("$ENV://DEPOSITAR_OIDC_CLIENT_SECRET", serialized)

    def test_unknown_inline_credentials_and_duplicate_keys_are_rejected(self):
        with self.assertRaisesRegex(edge.PublicEntryError, "fields"):
            edge.validate_public_entry_config(
                {**self.raw, "oidc_client_secret": "ignored"}
            )
        path = self.root / "duplicate.json"
        path.write_text('{"schema_version":1,"schema_version":1}')
        path.chmod(0o600)
        with self.assertRaisesRegex(edge.PublicEntryError, "duplicate_key"):
            edge.load_public_entry_config(path)

    def test_config_json_rejects_nonfinite_invalid_utf8_and_implicit_encodings(
        self,
    ):
        path = self.root / "entry.json"
        path.write_text(json.dumps(self.raw))
        path.chmod(0o600)
        for raw in (
            b'{"value":NaN}',
            b'{"value":Infinity}',
            b'{"value":-Infinity}',
            b'{"value":"\xff"}',
            json.dumps(self.raw).encode("utf-16"),
            json.dumps(self.raw).encode("utf-32"),
            json.dumps(self.raw).encode("utf-8-sig"),
        ):
            path.write_bytes(raw)
            with (
                self.subTest(raw=raw[:8]),
                self.assertRaisesRegex(
                    edge.PublicEntryError,
                    "^public_entry_configuration_invalid$",
                ),
            ):
                edge.load_public_entry_config(path)
        path.write_text(json.dumps(self.raw))
        with (
            patch.object(edge, "strict_json", side_effect=RecursionError),
            self.assertRaises(RecursionError),
        ):
            edge.load_public_entry_config(path)
        path.write_bytes(b" " * (edge.MAX_CONFIG_BYTES + 1))
        with self.assertRaisesRegex(
            edge.PublicEntryError, "^public_entry_file_size$"
        ):
            edge.load_public_entry_config(path)

    def test_secrets_require_private_regular_nonlinked_files(self):
        path = Path(self.raw["edge_secret_file"])
        path.chmod(0o644)
        with self.assertRaisesRegex(edge.PublicEntryError, "file_unsafe"):
            edge.validate_public_entry_config(self.raw)
        path.chmod(0o600)
        linked = self.root / "hardlink"
        os.link(path, linked)
        with self.assertRaisesRegex(edge.PublicEntryError, "file_unsafe"):
            edge.validate_public_entry_config(self.raw)
        linked.unlink()
        symlink = self.root / "symlink"
        symlink.symlink_to(path)
        with self.assertRaisesRegex(edge.PublicEntryError, "path_symlink"):
            edge.validate_public_entry_config(
                {**self.raw, "edge_secret_file": str(symlink)}
            )

    def test_private_file_parent_cannot_be_shared_or_writable(self):
        self.root.chmod(0o755)
        try:
            with self.assertRaisesRegex(
                edge.PublicEntryError, "file_parent_unsafe"
            ):
                edge.validate_public_entry_config(self.raw)
        finally:
            self.root.chmod(0o700)

    def test_invalid_secret_bytes_and_reused_paths_are_rejected(self):
        path = Path(self.raw["edge_secret_file"])
        for value in (
            "A" * 64,
            "a" * 63,
            "a" * 64 + "\n\n",
            "a" * 32 + "\x00" + "a" * 31,
        ):
            with self.subTest(value_length=len(value)):
                path.write_text(value)
                with self.assertRaises(edge.PublicEntryError):
                    edge.validate_public_entry_config(self.raw)
        path.write_text("a" * 64)
        with self.assertRaisesRegex(
            edge.PublicEntryError, "secret_paths_overlap"
        ):
            edge.validate_public_entry_config(
                {**self.raw, "redis_password_file": str(path)}
            )

    def test_public_origin_and_identity_endpoints_require_fixed_https(self):
        for name in ("public_origin", "oidc_issuer", "oidc_discovery"):
            for value in (
                "http://example.org",
                "https://user:pass@example.org",
                "https://example.org?x=1",
                "https://example.org/#x",
                "https://example.org\n",
                "https://bad'host.example.org",
                "https://bad;host.example.org",
            ):
                with self.subTest(field=name, value=value):
                    with self.assertRaises(edge.PublicEntryError):
                        edge.validate_public_entry_config(
                            {**self.raw, name: value}
                        )
        for value in (
            "https://example.org/",
            "https://example.org/path",
            "https://example.org:443",
        ):
            with self.assertRaises(edge.PublicEntryError):
                edge.validate_public_entry_config(
                    {**self.raw, "public_origin": value}
                )
        value = edge.validate_public_entry_config(
            {**self.raw, "public_origin": "https://public.example.org:9443"}
        )
        self.assertEqual(
            value.public_origin, "https://public.example.org:9443"
        )

    def test_limits_and_proxy_trust_reject_unsafe_values(self):
        for fields in (
            {"loopback_port": 18083},
            {"loopback_port": True},
            {"quota_global": 0},
            {"quota_per_account": 101},
            {"quota_window_seconds": 59},
            {"trusted_proxy_cidrs": ["0.0.0.0/0"]},
            {"trusted_proxy_cidrs": ["::/0"]},
            {"trusted_proxy_cidrs": ["10.0.0.1/24"]},
        ):
            with self.subTest(fields=fields):
                with self.assertRaises(edge.PublicEntryError):
                    edge.validate_public_entry_config({**self.raw, **fields})

    def test_explicit_network_subnets_are_private_canonical_and_separate(self):
        subnets = {
            "website": "10.253.250.0/28",
            "quota": "10.253.250.16/28",
            "outbound": "10.253.250.32/28",
        }
        config = edge.validate_public_entry_config(
            {**self.raw, "network_subnets": subnets}
        )
        plan = edge.render_public_entry(config)
        for name, subnet in subnets.items():
            self.assertEqual(
                plan["compose"]["networks"][name]["ipam"]["config"],
                [{"subnet": subnet}],
            )
        for changed in (
            None,
            [],
            {"website": subnets["website"]},
            {**subnets, "website": "10.253.250.1/28"},
            {**subnets, "website": "198.18.0.0/28"},
            {**subnets, "website": "10.253.250.0/23"},
            {**subnets, "website": "10.253.250.0/29"},
            {**subnets, "website": "::1/128"},
            {**subnets, "website": subnets["quota"]},
        ):
            with self.subTest(subnets=changed):
                with self.assertRaises(edge.PublicEntryError):
                    edge.validate_public_entry_config(
                        {**self.raw, "network_subnets": changed}
                    )

    def test_every_api_route_requires_cookie_identity(self):
        routes = self.routes()
        api = [
            route
            for route in routes.values()
            if route["uri"].startswith("/api/")
        ]
        self.assertEqual(
            {route["uri"] for route in api},
            {"/api/access", "/api/session", "/api/turn", "/api/overview"},
        )
        for route in api:
            oidc = route["plugins"]["openid-connect"]
            self.assertEqual(oidc["unauth_action"], "deny")
            self.assertFalse(oidc["bearer_only"])
            self.assertFalse(oidc["use_jwks"])
            self.assertFalse(oidc["set_access_token_header"])
            self.assertFalse(oidc["accept_none_alg"])
            self.assertFalse(oidc["accept_unsupported_alg"])
            self.assertTrue(oidc["session"]["cookie_secure"])
            self.assertEqual(
                oidc["_meta"]["error_response"],
                {"error": {"code": "authentication_required"}},
            )
        self.assertEqual(
            routes["login"]["plugins"]["openid-connect"]["unauth_action"],
            "auth",
        )
        self.assertFalse(
            any(route["uri"] in ("/*", "/api/*") for route in routes.values())
        )

    def test_origin_and_token_adapter_runs_around_oidc_rewrite(self):
        turn = self.routes()["turn"]["plugins"]
        before = turn["serverless-pre-function"]
        after = turn["serverless-post-function"]
        self.assertEqual(before["phase"], "rewrite")
        self.assertEqual(after["phase"], "rewrite")
        self.assertIn(
            "ctx.depositar_authorization = h.authorization",
            before["functions"][0],
        )
        self.assertIn("'Authorization','X-ID-Token'", before["functions"][0])
        # Every browser X-Depositar-* header is dropped, whatever its name.
        self.assertIn(
            "if string.sub(name, 1, 12) == 'x-depositar-' then",
            before["functions"][0],
        )
        self.assertIn("if h.origin ~=", before["functions"][0])
        self.assertIn(
            "require('depositar_identity').handler", after["functions"][0]
        )
        adapter = self.plan()["assets"]["depositar_identity.lua"]
        self.assertIn("claims.iss ~=", adapter)
        self.assertIn("'__Host-depositar-login'", before["functions"][0])
        public_before = self.routes()["public-home"]["plugins"][
            "serverless-pre-function"
        ]["functions"][0]
        self.assertIn(
            "core.request.set_header(ctx, 'Cookie', nil)", public_before
        )
        self.assertNotIn(
            "core.request.set_header(ctx, 'Cookie', nil)",
            before["functions"][0],
        )

    def test_account_and_global_limits_are_synchronous_fail_closed_stable(
        self,
    ):
        counter = self.routes()["turn"]["plugins"]["limit-count"]
        self.assertEqual(counter["policy"], "redis")
        self.assertFalse(counter["allow_degradation"])
        self.assertEqual(counter["sync_interval"], -1)
        self.assertNotIn("group", counter)
        self.assertEqual(len(counter["rules"]), 2)
        self.assertEqual(
            counter["rules"][0]["count"], "$http_x_depositar_turn_limit"
        )
        self.assertEqual(counter["rules"][1]["count"], 100)
        for rule, name in zip(counter["rules"], ("individual", "global")):
            self.assertIn("$http_x_depositar_" + name + "_period", rule["key"])
            self.assertEqual(
                rule["time_window"], "$http_x_depositar_" + name + "_ttl"
            )
        changed = edge.render_public_entry(
            replace(self.config, quota_global=200)
        )
        other = next(
            route
            for route in changed["apisix_routes"]["routes"]
            if route["id"] == "turn"
        )
        self.assertEqual(other["id"], "turn")
        self.assertEqual(
            other["plugins"]["limit-count"]["rules"][1]["count"], 200
        )
        self.assertIn(
            "limit-count", self.routes()["session-create"]["plugins"]
        )
        self.assertNotIn(
            "limit-count", self.routes()["session-delete"]["plugins"]
        )
        # One overview per committed turn: the turn quota bounds it.
        self.assertNotIn("limit-count", self.routes()["overview"]["plugins"])

    def test_only_loopback_is_published_and_private_services_are_bounded(self):
        plan = self.plan()
        compose = plan["compose"]
        apisix = compose["services"]["public-entry"]
        redis = compose["services"]["quota-redis"]
        self.assertEqual(apisix["ports"][0]["host_ip"], "127.0.0.1")
        self.assertEqual(apisix["ports"][0]["published"], "18084")
        self.assertNotIn("ports", redis)
        self.assertEqual(redis["networks"], ["quota"])
        self.assertTrue(compose["networks"]["quota"]["internal"])
        self.assertTrue(compose["networks"]["website"]["internal"])
        self.assertNotIn("public-web", compose["services"])
        for service in (apisix, redis):
            self.assertIn("@sha256:", service["image"])
            self.assertTrue(service["read_only"])
            self.assertEqual(service["cap_drop"], ["ALL"])
            self.assertIn("mem_limit", service)
            self.assertIn("pids_limit", service)
        self.assertIn("appendfsync always", plan["redis_config"])
        self.assertIn("maxmemory-policy noeviction", plan["redis_config"])
        self.assertFalse(plan["apisix_config"]["apisix"]["enable_admin"])
        self.assertFalse(plan["apisix_config"]["apisix"]["enable_control"])
        self.assertFalse(
            plan["apisix_config"]["nginx_config"]["http"]["enable_access_log"]
        )

    def test_ca_is_optional_and_never_disables_tls_verification(self):
        ca = self.root / "ca.pem"
        ca.write_text(
            "-----BEGIN CERTIFICATE-----\nfixture\n-----END CERTIFICATE-----\n"
        )
        ca.chmod(0o600)
        config = edge.validate_public_entry_config(
            {**self.raw, "oidc_ca_file": str(ca)}
        )
        plan = edge.render_public_entry(config)
        self.assertEqual(
            plan["apisix_config"]["apisix"]["ssl"]["ssl_trusted_certificate"],
            "/run/secrets/oidc-ca.pem",
        )
        self.assertTrue(
            plan["apisix_routes"]["routes"][4]["plugins"]["openid-connect"][
                "ssl_verify"
            ]
        )

    def mixed_raw(self, **extra):
        for name in ("guest_session_secret_file", "antibot_signing_key_file"):
            path = self.root / name
            path.write_text("a" * 64)
            path.chmod(0o600)
        return {
            **self.raw,
            "access_mode": "mixed",
            "guest_session_secret_file": str(
                self.root / "guest_session_secret_file"
            ),
            **extra,
        }

    def test_mixed_policy_rejects_missing_secret_and_unreserved_budgets(self):
        with self.assertRaisesRegex(
            edge.PublicEntryError, "guest_secret_required"
        ):
            edge.validate_public_entry_config(
                {**self.raw, "access_mode": "mixed"}
            )
        for extra in (
            {"access_mode": "invalid"},
            {"quota_per_guest": True},
            {"quota_per_guest": 10},
            {"quota_guest_pool": 2},
            {"quota_user_pool": 9},
            {"quota_guest_pool": 50},
            {"antibot_enabled": "true"},
            {"antibot_enabled": True},
        ):
            with (
                self.subTest(extra=extra),
                self.assertRaises(edge.PublicEntryError),
            ):
                edge.validate_public_entry_config(self.mixed_raw(**extra))
        edge.validate_public_entry_config(self.mixed_raw())

    def test_mixed_turn_uses_one_route_with_individual_pool_and_global_limits(
        self,
    ):
        config = edge.validate_public_entry_config(self.mixed_raw())
        plan = edge.render_public_entry(config)
        turns = [
            r
            for r in plan["apisix_routes"]["routes"]
            if r["uri"] == "/api/turn"
        ]
        self.assertEqual(len(turns), 1)
        plugins = turns[0]["plugins"]
        self.assertEqual(plugins["openid-connect"]["unauth_action"], "pass")
        self.assertEqual(
            [r["header_prefix"] for r in plugins["limit-count"]["rules"]],
            ["Individual", "Pool", "Global"],
        )
        self.assertIn("depositar-quota-response", plugins)
        self.assertTrue(plan["compose"]["x-depositar-plan"]["anonymous_ai"])

    def test_antibot_has_no_gateway_bypass_and_state_is_staged_privately(self):
        raw = self.mixed_raw(
            antibot_enabled=True,
            antibot_signing_key_file=str(
                self.root / "antibot_signing_key_file"
            ),
        )
        config = edge.validate_public_entry_config(raw)
        plan = edge.write_public_entry(config)
        services = plan["compose"]["services"]
        self.assertEqual(services["public-entry"]["ports"], [])
        self.assertEqual(
            services["public-edge"]["ports"][0]["host_ip"], "127.0.0.1"
        )
        self.assertNotIn("ports", services["antibot"])
        self.assertEqual(
            plan["apisix_config"]["nginx_config"]["http"]["real_ip_from"],
            ["public-edge"],
        )
        self.assertEqual(
            (self.state / "public-entry/antibot-data").stat().st_mode & 0o777,
            0o700,
        )

    def test_staging_is_private_and_refuses_overwrite(self):
        plan = edge.write_public_entry(self.config)
        output = self.state / "public-entry"
        self.assertEqual(output.stat().st_mode & 0o777, 0o700)
        self.assertEqual(
            (output / "compose.json").stat().st_mode & 0o777, 0o600
        )
        self.assertEqual((output / "redis-data").stat().st_mode & 0o777, 0o700)
        self.assertEqual(
            json.loads((output / "compose.json").read_text()), plan["compose"]
        )
        with self.assertRaises(FileExistsError):
            edge.write_public_entry(self.config)

    def test_quota_errors_precede_proxy_errors_without_mutating_inputs(self):
        for extra, code in (
            ({"quota_global": 0}, "limits_invalid"),
            ({"loopback_port": 18083}, "private_port_reserved"),
            ({"quota_per_account": 101}, "limits_invalid"),
            ({"quota_guest_pool": 2}, "pool_limits_invalid"),
            ({}, "trusted_proxy_invalid"),
        ):
            raw = self.mixed_raw(
                **extra, trusted_proxy_cidrs=["not-a-network"]
            )
            before = copy.deepcopy(raw)
            with (
                self.subTest(extra=extra),
                self.assertRaisesRegex(
                    edge.PublicEntryError, "^public_entry_" + code + "$"
                ),
            ):
                edge.validate_public_entry_config(raw)
            self.assertEqual(raw, before)

    def test_proxy_cidrs_preserve_order_and_reject_nonlists_and_duplicates(
        self,
    ):
        cidrs = ["2001:DB8::/32", "192.0.2.0/24"]
        raw = {**self.raw, "trusted_proxy_cidrs": cidrs}
        before = copy.deepcopy(raw)
        config = edge.validate_public_entry_config(raw)
        self.assertEqual(
            config.trusted_proxy_cidrs, ("2001:db8::/32", "192.0.2.0/24")
        )
        self.assertEqual(raw, before)
        self.assertEqual(
            edge.render_public_entry(config)["apisix_config"]["nginx_config"][
                "http"
            ]["real_ip_from"],
            ["2001:db8::/32", "192.0.2.0/24"],
        )
        for rejected in (
            tuple(cidrs),
            ["192.0.2.0/24", "192.0.2.0/24"],
            ["2001:DB8::/32", "2001:db8::/32"],
            [f"192.0.{index}.0/24" for index in range(17)],
        ):
            with (
                self.subTest(cidrs=rejected),
                self.assertRaisesRegex(
                    edge.PublicEntryError,
                    "^public_entry_trusted_proxy_invalid$",
                ),
            ):
                edge.validate_public_entry_config(
                    {**self.raw, "trusted_proxy_cidrs": rejected}
                )

    def test_ordered_routes_and_final_assets_match_returned_configuration(
        self,
    ):
        expected = [
            ("public-home", "/", ["GET", "HEAD"]),
            ("public-assets", "/assets/*", ["GET", "HEAD"]),
            ("public-favicon", "/favicon.ico", ["GET", "HEAD"]),
            ("public-health", "/healthz", ["GET"]),
            ("access", "/api/access", ["GET"]),
            ("session-create", "/api/session", ["POST"]),
            ("session-status", "/api/session", ["GET"]),
            ("session-withdraw", "/api/session", ["PATCH"]),
            ("session-delete", "/api/session", ["DELETE"]),
            ("turn", "/api/turn", ["POST"]),
            ("overview", "/api/overview", ["POST"]),
            ("login", "/auth/login", ["GET"]),
            ("callback", "/auth/callback", ["GET"]),
            ("logout", "/auth/logout", ["GET"]),
        ]
        ca = self.root / "ca.pem"
        ca.write_text(
            "-----BEGIN CERTIFICATE-----\nfixture\n-----END CERTIFICATE-----\n"
        )
        ca.chmod(0o600)
        mixed = self.mixed_raw()
        for raw in (
            self.raw,
            mixed,
            {
                **mixed,
                "antibot_enabled": True,
                "antibot_signing_key_file": str(
                    self.root / "antibot_signing_key_file"
                ),
                "oidc_ca_file": str(ca),
            },
        ):
            with self.subTest(
                access_mode=raw.get("access_mode", "login_required"),
                antibot_enabled=raw.get("antibot_enabled", False),
            ):
                config = edge.validate_public_entry_config(raw)
                plan = edge.render_public_entry(config)
                routes = plan["apisix_routes"]["routes"]
                self.assertEqual(
                    [
                        (route["id"], route["uri"], route["methods"])
                        for route in routes
                    ],
                    expected,
                )
                self.assertTrue(
                    all(
                        route["upstream"] is routes[0]["upstream"]
                        for route in routes
                    )
                )
                encoded_routes = plan["assets"]["apisix.yaml"]
                self.assertTrue(encoded_routes.endswith("#END\n"))
                self.assertEqual(
                    json.loads(encoded_routes.removesuffix("#END\n")),
                    plan["apisix_routes"],
                )
                self.assertEqual(
                    json.loads(plan["assets"]["config.yaml"]),
                    plan["apisix_config"],
                )
                self.assertFalse((self.state / "public-entry").exists())

    def test_upstream_pool_expires_before_frontend_closes_idle_connections(
        self,
    ):
        repo_root = Path(__file__).resolve().parents[4]
        frontend = (
            repo_root / "deploy/config/web-nginx/http.conf"
        ).read_text()
        timeout = re.search(
            r"^\s*keepalive_timeout\s+(\d+)s\s*;", frontend, re.M
        )
        self.assertIsNotNone(timeout)
        frontend_timeout = int(timeout[1])

        directory = self.root / "tls"
        directory.mkdir(mode=0o700)
        for filename in edge.tls.generation_files(*edge.tls.NATIVE_PEERS):
            path = directory / filename
            path.write_text("fixture\n")
            path.chmod(0o600)
        standalone = self.anonymous_raw()
        native = {
            **standalone,
            "native_gateway_subnet": "10.253.251.0/29",
            "native_gateway_tls": str(directory),
        }
        with patch.object(edge.tls, "certificate_serial", return_value="AA"):
            for raw, scheme, node in (
                (standalone, "http", "public-frontend:8080"),
                (native, "https", "10.253.251.2:8081"),
            ):
                config = edge.validate_public_entry_config(raw)
                assets = edge.render_public_entry(config)["assets"]
                routes = json.loads(
                    assets["apisix.yaml"].removesuffix("#END\n")
                )
                for route in routes["routes"]:
                    with self.subTest(scheme=scheme, route=route["id"]):
                        upstream = route["upstream"]
                        self.assertEqual(upstream["scheme"], scheme)
                        self.assertEqual(upstream["nodes"], {node: 1})
                        self.assertIn("keepalive_pool", upstream)
                        idle_timeout = upstream["keepalive_pool"][
                            "idle_timeout"
                        ]
                        self.assertEqual(idle_timeout, 4)
                        self.assertLess(idle_timeout, frontend_timeout)

    def test_office_edge_adds_only_the_sealed_origin_address_to_proxy_trust(
        self,
    ):
        directory = self.root / "edge-native-tls"
        directory.mkdir(mode=0o700)
        for filename in edge.tls.generation_files(*edge.tls.NATIVE_PEERS):
            path = directory / filename
            path.write_text("fixture\n")
            path.chmod(0o600)
        raw = self.anonymous_raw(
            native_gateway_subnet="10.253.251.0/29",
            native_gateway_tls=str(directory),
            edge_tls_subnet="10.253.251.8/29",
            trusted_proxy_cidrs=[],
        )
        config = edge.validate_public_entry_config(raw)
        with patch.object(edge.tls, "certificate_serial", return_value="AA"):
            plan = edge.render_public_entry(config)
        compose = plan["compose"]
        self.assertEqual(
            compose["services"]["public-edge"]["networks"]["edge-tls"],
            {"ipv4_address": "10.253.251.11"},
        )
        self.assertNotIn(
            "edge-tls", compose["services"]["public-entry"]["networks"]
        )
        self.assertIn(
            "set_real_ip_from 10.253.251.10/32;",
            plan["assets"]["antibot-nginx.conf"],
        )
        self.assertNotIn(
            "10.253.251.10/32",
            plan["apisix_config"]["nginx_config"]["http"]["real_ip_from"],
        )
        for invalid in (
            {"trusted_proxy_cidrs": ["192.0.2.10/32"]},
            {"edge_tls_subnet": raw["native_gateway_subnet"]},
            {"public_origin": "https://192.0.2.10"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                edge.validate_public_entry_config({**raw, **invalid})

    def test_session_management_routes_authenticate_without_quota(self):
        for raw in (self.raw, self.mixed_raw()):
            config = edge.validate_public_entry_config(raw)
            plan = edge.render_public_entry(config)
            routes = {
                route["id"]: route for route in plan["apisix_routes"]["routes"]
            }
            for identifier, method, reference in (
                ("session-status", "GET", "access"),
                ("session-withdraw", "PATCH", "session-delete"),
            ):
                with self.subTest(mode=config.access_mode, route=identifier):
                    self.assertIn(identifier, set(routes))
                    route = routes[identifier]
                    self.assertEqual(route["uri"], "/api/session")
                    self.assertEqual(route["methods"], [method])
                    plugins = route["plugins"]
                    self.assertEqual(plugins, routes[reference]["plugins"])
                    self.assertNotIn("limit-count", plugins)
                    self.assertNotIn("depositar-quota-response", plugins)
                    self.assertNotIn("depositar-quota-refund", plugins)
                    self.assertEqual(plugins["limit-req"]["rate"], 3)
                    self.assertEqual(plugins["limit-req"]["burst"], 12)
                    self.assertFalse(plugins["limit-req"]["allow_degradation"])

    def test_counted_routes_hide_shared_counts_from_browsers(self):
        for raw in (self.raw, self.mixed_raw(), self.anonymous_raw()):
            config = edge.validate_public_entry_config(raw)
            routes = {
                route["id"]: route
                for route in edge.render_public_entry(config)["apisix_routes"][
                    "routes"
                ]
            }
            with self.subTest(mode=config.access_mode):
                # Each counted route strips the site's, pool's and network's
                # remaining counts; only guest-mode turns rename a native
                # quota failure, as before.
                self.assertEqual(
                    {
                        identifier: route["plugins"][
                            "depositar-quota-response"
                        ]
                        for identifier, route in routes.items()
                        if "depositar-quota-response" in route["plugins"]
                    },
                    {
                        "session-create": {"translate": False},
                        "turn": {
                            "translate": config.access_mode != "login_required"
                        },
                    },
                )

    def test_only_counted_requests_can_return_their_reservation(self):
        for raw in (self.raw, self.mixed_raw(), self.anonymous_raw()):
            config = edge.validate_public_entry_config(raw)
            plan = edge.render_public_entry(config)
            routes = {
                route["id"]: route for route in plan["apisix_routes"]["routes"]
            }
            with self.subTest(mode=config.access_mode):
                # A busy turn, or a session the website had no room for,
                # releases exactly the counts its own route made.
                for identifier in ("turn", "session-create"):
                    plugins = routes[identifier]["plugins"]
                    self.assertEqual(
                        plugins["depositar-quota-refund"]["counters"],
                        [
                            rule["key"]
                            for rule in plugins["limit-count"]["rules"]
                        ],
                    )
                self.assertEqual(
                    [
                        identifier
                        for identifier, route in routes.items()
                        if "depositar-quota-refund" in route["plugins"]
                    ],
                    ["session-create", "turn"],
                )
                self.assertIn(
                    "depositar-quota-refund", plan["apisix_config"]["plugins"]
                )
                # A browser's nonce, proof or source network never reaches
                # the website.
                for route in routes.values():
                    function = route["plugins"]["serverless-pre-function"][
                        "functions"
                    ][0]
                    # Every browser X-Depositar-* header is dropped.
                    self.assertIn(
                        "string.sub(name, 1, 12) == 'x-depositar-'", function
                    )
                self.assertIn(
                    'name = "depositar-quota-refund"',
                    plan["assets"]["depositar-quota-refund.lua"],
                )
                mounts = {
                    mount["target"]: mount
                    for mount in plan["compose"]["services"]["public-entry"][
                        "volumes"
                    ]
                }
                mount = mounts[
                    "/usr/local/apisix/apisix/plugins/"
                    "depositar-quota-refund.lua"
                ]
                self.assertTrue(mount["read_only"])
                self.assertEqual(
                    Path(mount["source"]).name, "depositar-quota-refund.lua"
                )
                # The refund uses only commands the gateway user already has.
                self.assertIn(
                    "+eval +evalsha +pttl +set +incrby",
                    plan["assets"]["redis-start.sh"],
                )

    def anonymous_raw(self, **extra):
        raw = self.mixed_raw(
            access_mode="anonymous",
            antibot_enabled=True,
            antibot_signing_key_file=str(
                self.root / "antibot_signing_key_file"
            ),
            trusted_proxy_cidrs=["10.253.250.49/32"],
            network_subnets={
                "website": "10.253.250.0/28",
                "quota": "10.253.250.16/28",
                "outbound": "10.253.250.32/28",
                "antibot-gateway": "10.253.250.48/28",
            },
        )
        for field in edge.OIDC_FIELDS:
            raw.pop(field)
        return {**raw, **extra}

    def test_anonymous_mode_has_only_guests_and_short_default_windows(self):
        config = edge.validate_public_entry_config(self.anonymous_raw())
        self.assertEqual(
            (
                config.quota_per_guest,
                config.quota_per_network,
                config.quota_global,
                config.quota_window_seconds,
            ),
            (20, 60, 300, 3600),
        )
        self.assertFalse(any("oidc" in field for field in config.to_dict()))
        plan = edge.render_public_entry(config)
        routes = {
            route["id"]: route for route in plan["apisix_routes"]["routes"]
        }
        self.assertFalse({"login", "callback", "logout"} & set(routes))
        for route in routes.values():
            self.assertNotIn("openid-connect", route["plugins"])
        turn = routes["turn"]["plugins"]
        self.assertEqual(
            [rule["header_prefix"] for rule in turn["limit-count"]["rules"]],
            ["Individual", "Network", "Global"],
        )
        self.assertEqual(turn["limit-count"]["rules"][1]["count"], 60)
        self.assertIn("depositar-quota-response", turn)
        self.assertEqual(
            turn["depositar-quota-refund"]["counters"],
            [rule["key"] for rule in turn["limit-count"]["rules"]],
        )
        start = plan["assets"]["apisix-start.sh"]
        self.assertNotIn("OIDC", start)
        self.assertNotIn("openid-connect", plan["apisix_config"]["plugins"])
        self.assertNotIn("OIDC", plan["assets"]["config.yaml"])
        self.assertIn("exec /docker-entrypoint.sh docker-start", start)
        mounts = [
            volume["target"]
            for volume in plan["compose"]["services"]["public-entry"][
                "volumes"
            ]
        ]
        self.assertIn("/run/secrets/guest-session-secret", mounts)
        self.assertFalse(any("oidc" in target for target in mounts))
        self.assertTrue(plan["compose"]["x-depositar-plan"]["anonymous_ai"])
        # A challenge is cheap, so one network cannot start every session.
        sessions = routes["session-create"]["plugins"]["limit-count"]["rules"]
        self.assertEqual(
            [(rule["header_prefix"], rule["count"]) for rule in sessions],
            [("Individual", 10), ("Network", 40), ("Global", 1000)],
        )
        self.assertTrue(
            sessions[1]["key"].startswith(
                "network:$http_x_depositar_network_key:"
            )
        )
        for rule in sessions:
            self.assertEqual(
                rule["time_window"], "$http_x_depositar_session_ttl"
            )
        login = edge.render_public_entry(self.config)
        self.assertEqual(
            [
                (rule["header_prefix"], rule["count"])
                for rule in {
                    route["id"]: route
                    for route in login["apisix_routes"]["routes"]
                }["session-create"]["plugins"]["limit-count"]["rules"]
            ],
            [("Individual", 10), ("Global", 100)],
        )
        login = login["assets"]
        self.assertIn("DEPOSITAR_OIDC_CLIENT_SECRET", login["apisix-start.sh"])

    def test_anonymous_mode_trusts_only_named_private_proxies(self):
        for cidrs in (
            ["10.253.250.49/32"],
            ["127.0.0.1/32", "172.16.0.0/16", "192.168.1.0/24"],
            ["fd00:1:2::/48", "::1/128"],
        ):
            with self.subTest(accepted=cidrs):
                config = edge.validate_public_entry_config(
                    self.anonymous_raw(trusted_proxy_cidrs=cidrs)
                )
                self.assertEqual(list(config.trusted_proxy_cidrs), cidrs)
        for extra, code in (
            # Without a proxy, every visitor shares the proxy's network.
            ({"trusted_proxy_cidrs": []}, "trusted_proxy_required"),
            ({"trusted_proxy_cidrs": None}, "trusted_proxy_required"),
            # A public or wide range would let browsers name any address.
            ({"trusted_proxy_cidrs": ["0.0.0.0/1"]}, "trusted_proxy_invalid"),
            (
                {"trusted_proxy_cidrs": ["192.0.2.0/24"]},
                "trusted_proxy_invalid",
            ),
            ({"trusted_proxy_cidrs": ["10.0.0.0/8"]}, "trusted_proxy_invalid"),
            ({"trusted_proxy_cidrs": ["fc00::/7"]}, "trusted_proxy_invalid"),
            (
                {"trusted_proxy_cidrs": ["2001:db8::/48"]},
                "trusted_proxy_invalid",
            ),
            # The example's placeholder fails until an operator replaces it.
            (
                {"trusted_proxy_cidrs": ["REPLACE-WITH-PROXY-ADDRESS/32"]},
                "trusted_proxy_invalid",
            ),
        ):
            raw = self.anonymous_raw(**extra)
            if extra["trusted_proxy_cidrs"] is None:
                raw.pop("trusted_proxy_cidrs")
            with (
                self.subTest(rejected=extra),
                self.assertRaisesRegex(
                    edge.PublicEntryError, "^public_entry_" + code + "$"
                ),
            ):
                edge.validate_public_entry_config(raw)
        # The edge's fixed address needs the gateway subnet.
        raw = self.anonymous_raw()
        del raw["network_subnets"]["antibot-gateway"]
        for value in (raw, {**raw, "network_subnets": None}):
            if value["network_subnets"] is None:
                value = {
                    key: item
                    for key, item in value.items()
                    if key != "network_subnets"
                }
            with self.assertRaisesRegex(
                edge.PublicEntryError,
                "^public_entry_network_subnets_required$",
            ):
                edge.validate_public_entry_config(value)
        # The login modes keep their earlier proxy rules.
        edge.validate_public_entry_config(
            self.mixed_raw(trusted_proxy_cidrs=["192.0.2.0/24"])
        )

    def test_anonymous_gateway_trusts_the_pinned_edge_only(self):
        config = edge.validate_public_entry_config(self.anonymous_raw())
        plan = edge.render_public_entry(config)
        compose = plan["compose"]
        self.assertEqual(
            compose["services"]["public-edge"]["networks"],
            {"antibot-gateway": {"ipv4_address": "10.253.250.62"}},
        )
        self.assertEqual(
            compose["networks"]["antibot-gateway"]["ipam"]["config"],
            [{"subnet": "10.253.250.48/28", "ip_range": "10.253.250.48/29"}],
        )
        self.assertEqual(
            plan["apisix_config"]["nginx_config"]["http"]["real_ip_from"],
            ["10.253.250.62"],
        )
        # The login modes keep their deployed networks and host-name trust.
        mixed = edge.render_public_entry(
            edge.validate_public_entry_config(
                self.mixed_raw(
                    antibot_enabled=True,
                    antibot_signing_key_file=str(
                        self.root / "antibot_signing_key_file"
                    ),
                    network_subnets=self.anonymous_raw()["network_subnets"],
                )
            )
        )
        self.assertEqual(
            mixed["compose"]["services"]["public-edge"]["networks"],
            ["antibot-gateway"],
        )
        self.assertEqual(
            mixed["compose"]["networks"]["antibot-gateway"]["ipam"],
            {"config": [{"subnet": "10.253.250.48/28"}]},
        )
        self.assertEqual(
            mixed["apisix_config"]["nginx_config"]["http"]["real_ip_from"],
            ["public-edge"],
        )
        # The adapter refuses a request still from a proxy or a container.
        (options,) = {
            route["plugins"]["serverless-post-function"]["functions"][0]
            for route in plan["apisix_routes"]["routes"]
            if "serverless-post-function" in route["plugins"]
        }
        decoded = json.loads(
            json.loads(options.split("decode(", 1)[1].rsplit("))", 1)[0])
        )
        self.assertEqual(
            decoded["internal_networks"],
            [
                "10.253.250.49/32",
                "10.253.250.0/28",
                "10.253.250.16/28",
                "10.253.250.32/28",
                "10.253.250.48/28",
            ],
        )

    def test_anonymous_api_requests_are_rate_limited_per_network(self):
        config = edge.validate_public_entry_config(self.anonymous_raw())
        routes = {
            route["id"]: route
            for route in edge.render_public_entry(config)["apisix_routes"][
                "routes"
            ]
        }
        for identifier, route in routes.items():
            limit = route["plugins"]["limit-req"]
            with self.subTest(route=identifier):
                if identifier.startswith("public-"):
                    self.assertEqual(
                        (limit["key"], limit["rate"], limit["burst"]),
                        ("remote_addr", 3, 12),
                    )
                else:
                    # The adapter sets the network before this access phase.
                    self.assertEqual(
                        (limit["key"], limit["rate"], limit["burst"]),
                        ("http_x_depositar_client_network", 10, 40),
                    )
                self.assertFalse(limit["allow_degradation"])

    def test_anonymous_mode_rejects_login_settings_and_needs_a_challenge(self):
        for extra, code in (
            ({"oidc_issuer": self.raw["oidc_issuer"]}, "anonymous_oidc"),
            ({"oidc_client_id": "depositar-public"}, "anonymous_oidc"),
            (
                {
                    "oidc_session_secret_file": self.raw[
                        "oidc_session_secret_file"
                    ]
                },
                "anonymous_oidc",
            ),
            ({"oidc_ca_file": str(self.root / "ca.pem")}, "anonymous_oidc"),
            ({"antibot_enabled": False}, "anonymous_antibot_required"),
            ({"quota_per_account": 10}, "mode_fields"),
            ({"quota_guest_pool": 20}, "mode_fields"),
            ({"quota_pool_window_seconds": 600}, "mode_fields"),
            ({"quota_per_network": 0}, "limits_invalid"),
            ({"quota_network_window_seconds": 59}, "limits_invalid"),
            ({"session_per_network": 0}, "limits_invalid"),
            # Sessions nest like turns: guest, network, site.
            ({"session_per_network": 9}, "session_limits_invalid"),
            ({"session_global": 39}, "session_limits_invalid"),
            (
                {"session_limit": 50, "session_per_network": 45},
                "session_limits_invalid",
            ),
            # One network may start at most a quarter of the site's sessions.
            ({"session_global": 159}, "session_limits_invalid"),
        ):
            with (
                self.subTest(extra=extra),
                self.assertRaisesRegex(
                    edge.PublicEntryError, "^public_entry_" + code + "$"
                ),
            ):
                edge.validate_public_entry_config(self.anonymous_raw(**extra))
        raw = self.anonymous_raw()
        raw.pop("guest_session_secret_file")
        with self.assertRaisesRegex(
            edge.PublicEntryError, "guest_secret_required"
        ):
            edge.validate_public_entry_config(raw)
        # The login modes still need OIDC and know no network rule.
        for extra, code in (
            ({"quota_per_network": 60}, "mode_fields"),
            ({"quota_network_window_seconds": 600}, "mode_fields"),
            ({"session_per_network": 40}, "mode_fields"),
            ({"session_global": 1000}, "mode_fields"),
            ({"access_mode": "public"}, "access_mode_invalid"),
        ):
            with (
                self.subTest(login=extra),
                self.assertRaisesRegex(
                    edge.PublicEntryError, "^public_entry_" + code + "$"
                ),
            ):
                edge.validate_public_entry_config(self.mixed_raw(**extra))
        missing = dict(self.raw)
        missing.pop("oidc_issuer")
        with self.assertRaisesRegex(edge.PublicEntryError, "_fields$"):
            edge.validate_public_entry_config(missing)

    def test_each_rule_window_may_differ_but_limits_must_nest(self):
        accepted = (
            {},
            # A personal burst window inside the hourly network allowance.
            {"quota_individual_window_seconds": 600},
            # A short global window: 50 per 10 minutes is 300 per hour.
            {"quota_global": 50, "quota_global_window_seconds": 600},
            # A two-hour personal allowance may exceed one network hour.
            {
                "quota_per_guest": 100,
                "quota_individual_window_seconds": 7200,
            },
            {"quota_per_guest": 60},
            # One network may use up to a quarter of the site's turns.
            {"quota_per_network": 75},
        )
        for extra in accepted:
            with self.subTest(accepted=extra):
                edge.validate_public_entry_config(self.anonymous_raw(**extra))
        for extra in (
            {"quota_per_guest": 61},
            {"quota_per_network": 76},
            {"quota_per_network": 301},
            {"quota_per_network": 10, "quota_per_guest": 20},
            {
                "quota_per_network": 400,
                "quota_global": 50,
                "quota_global_window_seconds": 600,
            },
            {
                "quota_per_guest": 130,
                "quota_individual_window_seconds": 7200,
            },
        ):
            with (
                self.subTest(rejected=extra),
                self.assertRaisesRegex(
                    edge.PublicEntryError,
                    "^public_entry_network_limits_invalid$",
                ),
            ):
                edge.validate_public_entry_config(self.anonymous_raw(**extra))
        config = edge.validate_public_entry_config(
            self.anonymous_raw(
                quota_global=50, quota_global_window_seconds=600
            )
        )
        rules = {
            route["id"]: route
            for route in edge.render_public_entry(config)["apisix_routes"][
                "routes"
            ]
        }["turn"]["plugins"]["limit-count"]["rules"]
        self.assertEqual(
            [rule["time_window"] for rule in rules],
            [
                "$http_x_depositar_individual_ttl",
                "$http_x_depositar_network_ttl",
                "$http_x_depositar_global_ttl",
            ],
        )
        # The login modes compare their pools across windows the same way:
        # a daily pool of 100 needs at least 100 global turns per day.
        self.assertRaisesRegex(
            edge.PublicEntryError,
            "pool_limits_invalid",
            edge.validate_public_entry_config,
            self.mixed_raw(quota_global=4, quota_global_window_seconds=3600),
        )
        edge.validate_public_entry_config(
            self.mixed_raw(quota_global=5, quota_global_window_seconds=3600)
        )

    def test_earlier_configurations_keep_their_canonical_form(self):
        before = {
            "schema_version",
            "state_root",
            "public_origin",
            "oidc_issuer",
            "oidc_discovery",
            "oidc_client_id",
            "oidc_client_secret_file",
            "oidc_session_secret_file",
            "edge_secret_file",
            "redis_password_file",
            "access_mode",
            "quota_per_guest",
            "quota_guest_pool",
            "quota_user_pool",
            "antibot_enabled",
            "loopback_port",
            "quota_per_account",
            "quota_global",
            "quota_window_seconds",
            "session_limit",
            "session_window_seconds",
            "trusted_proxy_cidrs",
        }
        self.assertEqual(set(self.config.to_dict()), before)

    def test_public_profile_cannot_enable_trace_capture(self):
        for field, value in (
            ("trace_root", str(self.root / "private-trace")),
            ("capture", True),
        ):
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(
                    edge.PublicEntryError, "^public_entry_fields$"
                ),
            ):
                edge.validate_public_entry_config({**self.raw, field: value})


if __name__ == "__main__":
    unittest.main()
