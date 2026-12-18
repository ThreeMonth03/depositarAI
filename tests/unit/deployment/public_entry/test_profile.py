"""Public edge admission, private inputs and deployment boundaries."""

import copy
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from search.operations.deployment.public_entry import modes
from search.operations.deployment.public_entry import profile as edge
from search.operations.deployment.public_entry.quota import CEILINGS
from search.operations.deployment.public_entry.redis_disk import START_GUARD

pytestmark = [pytest.mark.integration, pytest.mark.host_runtime]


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
            "antibot_enabled": True,
            "trusted_proxy_cidrs": ["10.253.250.49/32"],
            "network_subnets": {
                "website": "10.253.250.0/28",
                "quota": "10.253.250.16/28",
                "outbound": "10.253.250.32/28",
                "antibot-gateway": "10.253.250.48/28",
            },
        }
        for index, name in enumerate(
            (
                "guest_session_secret_file",
                "antibot_signing_key_file",
                "edge_secret_file",
                "redis_password_file",
            )
        ):
            path = self.root / name
            path.write_text(str(index + 1) * 64 + "\n")
            path.chmod(0o600)
            self.raw[name] = str(path)
        self.config = edge.validate_public_entry_config(self.raw)

    def test_native_profile_projects_only_k3s_ingress_policy(self):
        tls_directory = self.root / "tls"
        config = replace(
            self.config,
            native_gateway_subnet="10.253.250.80/29",
            native_gateway_tls=tls_directory,
            quota_per_guest=12,
            quota_individual_window_seconds=60,
            observability_access=True,
        )
        projected = config.to_k3s_policy()
        self.assertEqual(config.public_origin, projected.public_origin)
        self.assertEqual(tls_directory, projected.tls_directory)
        self.assertEqual(
            config.trusted_proxy_cidrs, projected.trusted_proxy_cidrs
        )
        self.assertEqual(12, projected.quotas.quota_per_guest)
        self.assertEqual(60, projected.quotas.quota_individual_window_seconds)
        self.assertTrue(projected.observability_access)
        for retired in (
            self.config,
            replace(config, antibot_enabled=False),
            replace(config, edge_tls_subnet=config.native_gateway_subnet),
        ):
            with self.assertRaisesRegex(
                ValueError, "k3s_native_shadow_profile"
            ):
                retired.to_k3s_policy()

    def plan(self):
        return edge.render_public_entry(self.config)

    def test_ingress_ipam_uses_existing_configuration_without_new_fields(self):
        self.assertEqual(
            self.config.to_dict()["network_subnets"],
            self.raw["network_subnets"],
        )
        self.assertEqual(
            self.plan()["compose"]["networks"]["public-ingress"],
            {
                "driver": "bridge",
                "internal": False,
                "ipam": {"config": [{"subnet": "10.253.250.64/28"}]},
            },
        )

    def routes(self):
        return {
            route["id"]: route
            for route in self.plan()["apisix_routes"]["routes"]
        }

    def test_opt_in_guides_document_requirements_and_outcomes(self):
        repository = Path(__file__).resolve().parents[4]
        paths = (
            "docs/development/PUBLIC_ACCESS.md",
            "docs/guide/operations.md",
        )
        for path in paths:
            with self.subTest(path=path):
                guide = (repository / path).read_text()
                for requirement in (
                    "trace_directory",
                    "具持久性的共用 session Redis",
                    "trace-allowance-key",
                    "trace-deletion-contact",
                    "503 capture_unavailable",
                    "依一般流程建立搜尋對話",
                    "保留同意",
                ):
                    self.assertTrue(
                        requirement in guide, f"Guide is missing {requirement}"
                    )

    def test_quota_redis_keeps_automatic_aof_rewrite(self):
        config = self.plan()["redis_config"].splitlines()
        rewrite = next(
            (
                int(line.split()[1])
                for line in config
                if line.startswith("auto-aof-rewrite-percentage ")
            ),
            100,
        )
        self.assertEqual(rewrite, 100)
        self.assertIn("appendfsync always", config)

    def test_quota_aof_limit_reserves_existing_files_and_blocks_growth(self):
        data = self.root / "quota"
        aof = data / "appendonlydir"
        aof.mkdir(parents=True)
        tail = aof / "appendonly.aof.1.incr.aof"
        tail.write_bytes(b"x" * 4096)
        (aof / "appendonly.aof.1.base.rdb").write_bytes(b"x" * 8192)
        (aof / "appendonly.aof.manifest").write_text(
            "file appendonly.aof.1.base.rdb seq 1 type b\n"
            "file appendonly.aof.1.incr.aof seq 1 type i\n"
        )
        start = self.plan()["assets"]["redis-start.sh"]
        self.assertIn(START_GUARD, start)
        command = [
            "/bin/sh",
            "-eu",
            "-c",
            START_GUARD
            + 'quota_disk_limit "$1" 160 4 32\n'
            + 'exec "$2" -S -B "$3" "$4"',
            "fixture",
            str(data),
            sys.executable,
            str(Path(__file__).with_name("fixtures") / "quota_file_limit.py"),
            str(tail),
        ]
        subprocess.run(command, check=True, capture_output=True)
        retry = subprocess.run(command, check=False, capture_output=True)
        self.assertNotEqual(retry.returncode, 0)
        self.assertEqual(retry.stderr, b"quota_redis_disk_capacity\n")

    def test_tightened_ceilings_share_normal_counter_keys_and_windows(self):
        original = self.routes()
        self.raw["tightened_quotas"] = {
            name: edge.DEFAULT_LIMITS[name] // 2 for name in CEILINGS
        }
        self.config = edge.validate_public_entry_config(self.raw)
        plan = self.plan()
        for service in ("public-entry", "public-edge"):
            for mount in plan["compose"]["services"][service]["volumes"]:
                if mount["target"] == modes.MOUNT:
                    self.assertTrue(mount["read_only"])
                    self.assertEqual(
                        mount["source"],
                        str(self.state / modes.STATE_DIRECTORY),
                    )
                    break
            else:
                self.fail(f"{service} missing mode state mount")
        self.assertEqual(
            plan["compose"]["x-depositar-plan"]["quota_modes"],
            {
                "normal": {
                    name: edge.DEFAULT_LIMITS[name] for name in CEILINGS
                },
                "tightened": self.raw["tightened_quotas"],
            },
        )
        for route in ("turn", "session-create"):
            old = original[route]["plugins"]
            current = self.routes()[route]["plugins"]
            self.assertEqual(current["limit-count"], old["limit-count"])
            self.assertEqual(
                current["depositar-quota-refund"],
                old["depositar-quota-refund"],
            )

    def test_tightened_ceilings_must_be_bounded_and_preapproved_as_a_set(self):
        normal = {name: edge.DEFAULT_LIMITS[name] for name in CEILINGS}
        with (
            self.subTest("equal"),
            self.assertRaisesRegex(
                edge.PublicEntryError, "tightened_quotas_invalid"
            ),
        ):
            edge.validate_public_entry_config(
                {**self.raw, "tightened_quotas": normal}
            )
        for ceilings in (
            {"quota_per_guest": 1},
            {**normal, "quota_global": normal["quota_global"] + 1},
            {**normal, "session_window_seconds": 1800},
        ):
            with (
                self.subTest(ceilings=ceilings),
                self.assertRaisesRegex(
                    edge.PublicEntryError, "tightened_quotas_invalid"
                ),
            ):
                edge.validate_public_entry_config(
                    {**self.raw, "tightened_quotas": ceilings}
                )

    def test_private_path_config_loads_and_contains_no_credentials(self):
        path = self.root / "entry.json"
        path.write_text(json.dumps(self.raw))
        path.chmod(0o600)
        self.assertEqual(edge.load_public_entry_config(path), self.config)
        serialized = json.dumps(self.plan())
        self.assertNotIn("1" * 64, serialized)
        self.assertNotIn('"' + "2" * 64 + '"', serialized)
        self.assertIn("$ENV://DEPOSITAR_REDIS_PASSWORD", serialized)

    def test_unknown_inline_credentials_and_duplicate_keys_are_rejected(self):
        with self.assertRaisesRegex(edge.PublicEntryError, "fields"):
            edge.validate_public_entry_config(
                {**self.raw, "inline_secret": "ignored"}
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

    def test_public_origin_requires_fixed_https(self):
        for value in (
            "http://example.org",
            "https://user:pass@example.org",
            "https://example.org?x=1",
            "https://example.org/#x",
            "https://example.org\n",
            "https://bad'host.example.org",
            "https://bad;host.example.org",
        ):
            with self.subTest(value=value):
                with self.assertRaises(edge.PublicEntryError):
                    edge.validate_public_entry_config(
                        {**self.raw, "public_origin": value}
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

    def test_native_https_accepts_public_entry_authorities(self):
        for authority, port in (
            ("192.0.2.10", 443),
            ("intranet", 443),
            ("[2001:db8::10]:8443", 8443),
        ):
            with self.subTest(authority=authority):
                origin = "https://" + authority
                self.config = edge.validate_public_entry_config(
                    {**self.raw, "public_origin": origin}
                )
                self.plan()
                result = subprocess.run(
                    [
                        sys.executable,
                        "-S",
                        "-B",
                        edge.ROOT / "scripts/edge_tls.py",
                        "render-native",
                        "--public-origin",
                        origin,
                        "--bind-address",
                        "192.0.2.10",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=5,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(
                    f'proxy_set_header Host "{authority}";', result.stdout
                )
                self.assertIn(f"listen 192.0.2.10:{port} ", result.stdout)

    def test_limits_and_proxy_trust_reject_unsafe_values(self):
        for fields in (
            {"loopback_port": 18083},
            {"loopback_port": True},
            {"quota_global": 0},
            {"quota_per_guest": 10001},
            {"quota_window_seconds": 59},
            {"trusted_proxy_cidrs": ["0.0.0.0/0"]},
            {"trusted_proxy_cidrs": ["::/0"]},
            {"trusted_proxy_cidrs": ["10.0.0.1/24"]},
        ):
            with self.subTest(fields=fields):
                with self.assertRaises(edge.PublicEntryError):
                    edge.validate_public_entry_config({**self.raw, **fields})

    def test_abuse_allowlist_uses_nginx_address_families(self):
        for cidr in (
            "fe80::%fixture/64",
            "::ffff:192.0.2.5/128",
            "::ffff:c000:200/120",
        ):
            with (
                self.subTest(cidr=cidr),
                self.assertRaises(edge.PublicEntryError),
            ):
                edge.validate_public_entry_config(
                    {**self.raw, "abuse_allowlist": [cidr]}
                )
        cidrs = ("192.0.2.0/24", "2001:db8::/64")
        config = edge.validate_public_entry_config(
            {**self.raw, "abuse_allowlist": list(cidrs)}
        )
        self.assertEqual(config.abuse_allowlist, cidrs)

    def test_explicit_network_subnets_are_private_canonical_and_separate(self):
        subnets = self.raw["network_subnets"]
        config = edge.validate_public_entry_config(
            {**self.raw, "network_subnets": subnets}
        )
        plan = edge.render_public_entry(config)
        for name, subnet in subnets.items():
            self.assertEqual(
                plan["compose"]["networks"][name]["ipam"]["config"],
                [{"subnet": subnet, "ip_range": "10.253.250.48/29"}]
                if name == "antibot-gateway"
                else [{"subnet": subnet}],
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
            {
                "/api/access",
                "/api/session",
                "/api/turn",
                "/api/overview",
                "/api/interactions",
            },
        )
        for route in api:
            self.assertIn("serverless-post-function", route["plugins"])
        wildcard_routes = {
            name
            for name, route in routes.items()
            if route["uri"] in ("/*", "/api/*")
        }
        self.assertEqual(wildcard_routes, {"public-not-found"})
        fallback = routes["public-not-found"]
        self.assertEqual(fallback["methods"], ["GET", "HEAD"])
        self.assertLess(fallback["priority"], 0)
        self.assertEqual(fallback["plugins"]["proxy-rewrite"], {"uri": "/404"})
        path_rule = fallback["vars"][1][2]
        for reserved in (
            "/api",
            "/api/turn",
            "/v1/x",
            "/.hidden",
            "/_private",
        ):
            self.assertIsNone(re.match(path_rule, reserved))

    def test_origin_and_token_adapter_run_in_rewrite(self):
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
        self.assertIn("ctx.depositar_challenge", adapter)
        self.assertIn("ctx.depositar_challenge", before["functions"][0])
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

    def test_guest_network_and_site_limits_are_synchronous_and_fail_closed(
        self,
    ):
        counter = self.routes()["turn"]["plugins"]["limit-count"]
        self.assertEqual(counter["policy"], "redis")
        self.assertFalse(counter["allow_degradation"])
        self.assertEqual(counter["sync_interval"], -1)
        self.assertNotIn("group", counter)
        self.assertEqual(len(counter["rules"]), 3)
        self.assertEqual(
            counter["rules"][0]["count"], "$http_x_depositar_turn_limit"
        )
        self.assertEqual(counter["rules"][1]["count"], 60)
        self.assertEqual(counter["rules"][2]["count"], 300)
        for rule, name in zip(
            counter["rules"], ("individual", "network", "global")
        ):
            self.assertIn("$http_x_depositar_" + name + "_period", rule["key"])
            self.assertEqual(
                rule["time_window"], "$http_x_depositar_" + name + "_ttl"
            )
        changed = edge.render_public_entry(
            replace(self.config, quota_global=400)
        )
        other = next(
            route
            for route in changed["apisix_routes"]["routes"]
            if route["id"] == "turn"
        )
        self.assertEqual(other["id"], "turn")
        self.assertEqual(
            other["plugins"]["limit-count"]["rules"][2]["count"], 400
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
        self.assertEqual(apisix["ports"], [])
        edge_ports = compose["services"]["public-edge"]["ports"]
        self.assertEqual(edge_ports[0]["host_ip"], "127.0.0.1")
        self.assertEqual(edge_ports[0]["published"], "18084")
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

    def test_antibot_has_no_gateway_bypass_and_state_is_staged_privately(self):
        config = self.config
        plan = edge.write_public_entry(config)
        services = plan["compose"]["services"]
        self.assertEqual(services["public-entry"]["ports"], [])
        self.assertEqual(
            services["public-edge"]["ports"][0]["host_ip"], "127.0.0.1"
        )
        self.assertNotIn("ports", services["antibot"])
        self.assertEqual(
            plan["apisix_config"]["nginx_config"]["http"]["real_ip_from"],
            ["10.253.250.62"],
        )
        self.assertEqual(
            (self.state / "public-entry/antibot-data").stat().st_mode & 0o777,
            0o700,
        )

    def test_header_and_io_budgets_reach_the_apisix_nginx_template(self):
        nginx = self.plan()["apisix_config"]["nginx_config"]
        snippet = nginx["http_configuration_snippet"]
        self.assertIn("client_header_buffer_size 1k;", snippet)
        self.assertIn("large_client_header_buffers 2 8k;", snippet)
        self.assertIn("reset_timedout_connection on;", snippet)
        for name in (
            "client_header_timeout",
            "client_body_timeout",
            "send_timeout",
            "keepalive_timeout",
        ):
            with self.subTest(name=name):
                self.assertEqual(nginx["http"][name], "5s")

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
            ({"quota_per_guest": 10001}, "limits_invalid"),
            ({"quota_per_network": 76}, "network_limits_invalid"),
            ({}, "trusted_proxy_invalid"),
        ):
            raw = self.anonymous_raw(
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
        cidrs = ["FD00:1:2::/48", "192.168.1.0/24"]
        raw = {**self.raw, "trusted_proxy_cidrs": cidrs}
        before = copy.deepcopy(raw)
        config = edge.validate_public_entry_config(raw)
        self.assertEqual(
            config.trusted_proxy_cidrs, ("fd00:1:2::/48", "192.168.1.0/24")
        )
        self.assertEqual(raw, before)
        nginx = edge.render_public_entry(config)["assets"][
            "antibot-nginx.conf"
        ]
        self.assertLess(
            nginx.index("set_real_ip_from fd00:1:2::/48;"),
            nginx.index("set_real_ip_from 192.168.1.0/24;"),
        )
        for rejected in (
            tuple(cidrs),
            ["192.168.1.0/24", "192.168.1.0/24"],
            ["FD00:1:2::/48", "fd00:1:2::/48"],
            [f"192.168.{index}.0/24" for index in range(17)],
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
            ("public-help", "/help", ["GET", "HEAD"]),
            ("public-privacy", "/privacy", ["GET", "HEAD"]),
            ("public-trace-policy", "/trace-policy.json", ["GET"]),
            ("public-assets", "/assets/*", ["GET", "HEAD"]),
            ("public-favicon", "/favicon.ico", ["GET", "HEAD"]),
            ("public-robots", "/robots.txt", ["GET", "HEAD"]),
            ("public-security", "/.well-known/security.txt", ["GET", "HEAD"]),
            ("public-social-preview", "/social-preview.png", ["GET", "HEAD"]),
            ("public-health", "/healthz", ["GET"]),
            ("access", "/api/access", ["GET"]),
            ("session-create", "/api/session", ["POST"]),
            ("session-status", "/api/session", ["GET"]),
            ("session-withdraw", "/api/session", ["PATCH"]),
            ("session-delete", "/api/session", ["DELETE"]),
            ("turn", "/api/turn", ["POST"]),
            ("overview", "/api/overview", ["POST"]),
            ("interactions", "/api/interactions", ["POST"]),
            ("public-not-found", "/*", ["GET", "HEAD"]),
        ]
        plan = self.plan()
        routes = plan["apisix_routes"]["routes"]
        for route in routes:
            headers = route["plugins"]["response-rewrite"]["headers"]["set"]
            with self.subTest(route=route["id"]):
                if route["id"] == "public-assets":
                    self.assertNotIn("Cache-Control", headers)
                else:
                    self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(
            [
                (route["id"], route["uri"], route["methods"])
                for route in routes
            ],
            expected,
        )
        self.assertTrue(
            all(route["upstream"] is routes[0]["upstream"] for route in routes)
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
            native_gateway_subnet="10.253.250.80/29",
            native_gateway_tls=str(directory),
            edge_tls_subnet="10.253.250.96/29",
            trusted_proxy_cidrs=[],
        )
        raw["network_subnets"] = {
            **raw["network_subnets"],
            "website": "10.253.250.64/28",
        }
        config = edge.validate_public_entry_config(raw)
        with patch.object(edge.tls, "certificate_serial", return_value="AA"):
            plan = edge.render_public_entry(config)
        compose = plan["compose"]
        self.assertEqual(
            compose["services"]["public-edge"]["networks"]["edge-tls"],
            {"ipv4_address": "10.253.250.99"},
        )
        self.assertEqual(
            compose["networks"]["public-ingress"]["ipam"]["config"],
            [{"subnet": "10.253.250.112/28"}],
        )
        self.assertNotIn(
            "edge-tls", compose["services"]["public-entry"]["networks"]
        )
        self.assertIn(
            "set_real_ip_from 10.253.250.98/32;",
            plan["assets"]["antibot-nginx.conf"],
        )
        self.assertNotIn(
            "10.253.250.98/32",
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
        routes = self.routes()
        for identifier, method, reference in (
            ("session-status", "GET", "access"),
            ("session-withdraw", "PATCH", "session-delete"),
        ):
            with self.subTest(route=identifier):
                self.assertIn(identifier, set(routes))
                route = routes[identifier]
                self.assertEqual(route["uri"], "/api/session")
                self.assertEqual(route["methods"], [method])
                plugins = route["plugins"]
                self.assertEqual(plugins, routes[reference]["plugins"])
                self.assertNotIn("limit-count", plugins)
                self.assertNotIn("depositar-quota-response", plugins)
                self.assertNotIn("depositar-quota-refund", plugins)
                self.assertEqual(plugins["limit-req"]["rate"], 10)
                self.assertEqual(plugins["limit-req"]["burst"], 40)
                self.assertFalse(plugins["limit-req"]["allow_degradation"])

    def test_counted_routes_hide_shared_counts_from_browsers(self):
        routes = {
            route["id"]: route
            for route in self.plan()["apisix_routes"]["routes"]
        }
        # Each counted route strips the site's, pool's and network's
        # remaining counts; only guest-mode turns rename a native
        # quota failure, as before.
        self.assertEqual(
            {
                identifier: route["plugins"]["depositar-quota-response"]
                for identifier, route in routes.items()
                if "depositar-quota-response" in route["plugins"]
            },
            {
                "session-create": {"translate": False},
                "turn": {"translate": True},
            },
        )

    def test_only_counted_requests_can_return_their_reservation(self):
        plan = self.plan()
        routes = {
            route["id"]: route for route in plan["apisix_routes"]["routes"]
        }
        # A busy turn, or a session the website had no room for,
        # releases exactly the counts its own route made.
        for identifier in ("turn", "session-create"):
            plugins = routes[identifier]["plugins"]
            self.assertEqual(
                plugins["depositar-quota-refund"]["counters"],
                [rule["key"] for rule in plugins["limit-count"]["rules"]],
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
            for mount in plan["compose"]["services"]["public-entry"]["volumes"]
        }
        mount = mounts[
            "/usr/local/apisix/apisix/plugins/depositar-quota-refund.lua"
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
        return {**self.raw, **extra}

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

    def test_anonymous_gateway_trusts_the_pinned_edge_only(self):
        config = edge.validate_public_entry_config(self.anonymous_raw())
        plan = edge.render_public_entry(config)
        compose = plan["compose"]
        self.assertEqual(
            compose["services"]["public-edge"]["networks"],
            {
                "antibot-gateway": {"ipv4_address": "10.253.250.62"},
                "public-ingress": {"gw_priority": 1},
            },
        )
        self.assertEqual(
            compose["networks"]["antibot-gateway"]["ipam"]["config"],
            [{"subnet": "10.253.250.48/28", "ip_range": "10.253.250.48/29"}],
        )
        self.assertEqual(
            plan["apisix_config"]["nginx_config"]["http"]["real_ip_from"],
            ["10.253.250.62"],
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
            ({"antibot_enabled": False}, "anonymous_antibot_required"),
            ({"antibot_enabled": "true"}, "antibot_invalid"),
            ({"quota_per_guest": True}, "limits_invalid"),
            ({"access_mode": "public"}, "access_mode_invalid"),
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
        raw = self.anonymous_raw()
        raw.pop("antibot_signing_key_file")
        with self.assertRaisesRegex(
            edge.PublicEntryError, "antibot_secret_required"
        ):
            edge.validate_public_entry_config(raw)

    def test_retired_fields_are_rejected_before_material_is_opened(self):
        for field in (
            "oidc_issuer",
            "oidc_discovery",
            "oidc_client_id",
            "oidc_client_secret_file",
            "oidc_session_secret_file",
            "oidc_ca_file",
            "quota_per_account",
            "quota_guest_pool",
            "quota_user_pool",
            "quota_pool_window_seconds",
            "oidc_client_secret",
        ):
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(
                    edge.PublicEntryError, "^public_entry_oidc_retired$"
                ) as caught,
            ):
                edge.validate_public_entry_config({field: "private-sentinel"})
            expected = "oidc_*" if field == "oidc_client_secret" else field
            self.assertEqual(caught.exception.remove_fields, (expected,))
        for mode in ("mixed", "login_required"):
            with (
                self.subTest(mode=mode),
                self.assertRaisesRegex(
                    edge.PublicEntryError, "^public_entry_access_mode_retired$"
                ),
            ):
                edge.validate_public_entry_config(
                    {**self.raw, "access_mode": mode}
                )

    def test_each_rule_window_may_differ_but_limits_must_nest(self):
        accepted = (
            {},
            # A personal burst window inside the hourly network allowance.
            {"quota_individual_window_seconds": 600},
            # Each shorter global window fits within one network window.
            {"quota_global_window_seconds": 600},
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
            {"quota_global": 50, "quota_global_window_seconds": 600},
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
            self.anonymous_raw(quota_global_window_seconds=600)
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

    def test_network_share_counts_each_intersecting_window(self):
        for network, site, limit in (
            (1800, 3600, 37),
            (2000, 3600, 25),
            (3600, 2300, 37),
        ):
            with self.subTest(network=network, site=site):
                raw = self.anonymous_raw(
                    quota_network_window_seconds=network,
                    quota_global_window_seconds=site,
                    quota_per_network=limit,
                )
                edge.validate_public_entry_config(raw)
                with self.assertRaisesRegex(
                    edge.PublicEntryError,
                    "^public_entry_network_limits_invalid$",
                ):
                    edge.validate_public_entry_config(
                        {**raw, "quota_per_network": limit + 1}
                    )

    def test_tightened_network_share_uses_the_same_window_bound(self):
        raw = self.anonymous_raw(
            quota_network_window_seconds=1800, quota_per_network=37
        )
        tightened = {name: edge.DEFAULT_LIMITS[name] for name in CEILINGS}
        tightened.update(quota_global=240, quota_per_network=30)
        edge.validate_public_entry_config(
            {**raw, "tightened_quotas": tightened}
        )
        with self.assertRaisesRegex(
            edge.PublicEntryError, "^public_entry_network_limits_invalid$"
        ):
            edge.validate_public_entry_config(
                {
                    **raw,
                    "tightened_quotas": {**tightened, "quota_per_network": 31},
                }
            )

    def test_earlier_configurations_keep_their_canonical_form(self):
        before = {
            "schema_version",
            "state_root",
            "public_origin",
            "edge_secret_file",
            "redis_password_file",
            "access_mode",
            "quota_per_guest",
            "antibot_enabled",
            "loopback_port",
            "quota_global",
            "quota_window_seconds",
            "quota_per_network",
            "session_limit",
            "session_window_seconds",
            "session_per_network",
            "session_global",
            "trusted_proxy_cidrs",
            "network_subnets",
            "guest_session_secret_file",
            "antibot_signing_key_file",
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
