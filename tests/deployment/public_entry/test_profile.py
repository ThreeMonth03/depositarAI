"""The limits of an entry policy, and the files that it leads to."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from depositarai.operations.deployment import (
    entry_settings,
    gateway_config,
    tls,
)
from depositarai.operations.deployment.public_entry.policy import (
    MODE_OPEN_FILE,
    QUOTA_DEFAULTS,
)
from depositarai.operations.deployment.public_entry.profile import (
    PublicEntryError,
    validate_entry_policy,
)
from depositarai.operations.deployment.public_entry.quota import CEILINGS
from depositarai.operations.deployment.public_entry.redis_disk import (
    START_GUARD,
)
from depositarai.operations.shared.paths import repository_root


def entry(**settings):
    """Render the files of the entry for an ``entryPolicy``."""
    policy = entry_settings.K3sEntryPolicy(
        "https://office.example.test",
        Path("/fixture/tls"),
        **validate_entry_policy(settings),
    )
    with patch.object(tls, "certificate_serial", return_value="AA"):
        return entry_settings.render(
            policy,
            dns_service_ip="203.0.113.53",
            internal_cidrs=["203.0.113.0/25"],
            front_machine_peer="192.0.2.7",
            client_fingerprints=["a" * 64],
        )["entrySettings"]


def routes(**settings):
    text = entry(**settings)["apisix.yaml"].removesuffix("#END\n")
    return {route["id"]: route for route in json.loads(text)["routes"]}


class PublicEntryTests(unittest.TestCase):
    def rejects(self, code, **settings):
        with (
            self.subTest(settings=settings),
            self.assertRaisesRegex(
                PublicEntryError, "^public_entry_" + code + ": "
            ),
        ):
            validate_entry_policy(settings)

    def test_quota_redis_keeps_automatic_aof_rewrite(self):
        config = entry()["redis.conf"].splitlines()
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
        self.assertIn("maxmemory-policy volatile-lfu", config)

    def test_quota_aof_limit_reserves_existing_files_and_blocks_growth(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        data = Path(temporary.name) / "quota"
        aof = data / "appendonlydir"
        aof.mkdir(parents=True)
        tail = aof / "appendonly.aof.1.incr.aof"
        tail.write_bytes(b"x" * 4096)
        (aof / "appendonly.aof.1.base.rdb").write_bytes(b"x" * 8192)
        (aof / "appendonly.aof.manifest").write_text(
            "file appendonly.aof.1.base.rdb seq 1 type b\n"
            "file appendonly.aof.1.incr.aof seq 1 type i\n"
        )
        script = entry()["redis-start.sh"]
        self.assertIn(START_GUARD, script)
        # 512 MiB for the store, 2 MiB for metadata, 112 MiB per file.
        self.assertIn("\nquota_disk_limit /data 524288 2048 114688\n", script)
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

    def test_old_policy_keeps_the_same_limits_and_counters(self):
        ceilings = {name: QUOTA_DEFAULTS[name] // 2 for name in CEILINGS}
        old = dict(ceilings)
        old["session_limit"] = old.pop("session_per_guest")
        self.assertEqual(
            routes(
                session_limit=10,
                quota_individual_window_seconds=1800,
                tightened_quotas=old,
            ),
            routes(
                session_per_guest=10,
                quota_guest_window_seconds=1800,
                tightened_quotas=ceilings,
            ),
        )
        self.assertEqual(
            self.identity_options(quota_individual_window_seconds=1800)[
                "windows"
            ]["Individual"],
            1800,
        )
        self.rejects("fields", session_limit=10, session_per_guest=9)
        self.rejects("fields", tightened_quotas=old | {"session_per_guest": 4})

    def test_the_entry_can_close_without_smaller_quotas(self):
        assets = entry()
        nginx = assets["antibot-nginx.conf"]
        # Both the local listener and the office hop use the same switch.
        self.assertEqual(
            nginx.count(f"set $entry_open '{MODE_OPEN_FILE}';"), 2
        )
        for route in ("turn", "session-create"):
            self.assertNotIn(MODE_OPEN_FILE, json.dumps(routes()[route]))

    def test_only_opted_in_sites_log_raw_addresses(self):
        for settings, raw in (
            ({}, False),
            ({"observability_access": False}, False),
            ({"observability_access": True}, True),
        ):
            text = "\n".join(entry(**settings).values())
            formats = dict(re.findall(r"log_format (\w+) ([^;]+);", text))
            # A log without a format of its own would be a KeyError here.
            fields = [
                formats[f"{log} ".split(" ")[1]]
                for log in re.findall(r"access_log ([^;]+);", text)
            ]
            with self.subTest(settings=settings):
                self.assertEqual(
                    raw,
                    bool(re.search(r"_addr|forwarded|agent", str(fields))),
                )

    def test_tightened_ceilings_share_normal_counter_keys_and_windows(self):
        original = routes()
        ceilings = {name: QUOTA_DEFAULTS[name] // 2 for name in CEILINGS}
        tightened = routes(tightened_quotas=ceilings)
        nginx = entry(tightened_quotas=ceilings)["antibot-nginx.conf"]
        self.assertIn(f"set $entry_open '{MODE_OPEN_FILE}';", nginx)
        for route, counts in (
            ("turn", "10, 30, 150"),
            ("session-create", "5, 20, 500"),
        ):
            functions = tightened[route]["plugins"]["serverless-post-function"]
            source = "\n".join(functions["functions"])
            self.assertIn(MODE_OPEN_FILE, source)
            self.assertIn("local counts = {" + counts + "}", source)
            if route == "turn":
                self.assertIn("'X-Depositar-Turn-Limit', '10'", source)
            for plugin in ("limit-count", "depositar-quota-refund"):
                self.assertEqual(
                    original[route]["plugins"][plugin],
                    tightened[route]["plugins"][plugin],
                )

    def test_tightened_ceilings_must_be_bounded_and_preapproved_as_a_set(self):
        normal = {name: QUOTA_DEFAULTS[name] for name in CEILINGS}
        for ceilings in (
            normal,
            {"quota_per_guest": 1},
            {**normal, "quota_global": normal["quota_global"] + 1},
            {**normal, "session_window_seconds": 1800},
        ):
            self.rejects("tightened_quotas_invalid", tightened_quotas=ceilings)

    def test_limits_and_unknown_fields_are_rejected(self):
        for code, settings in (
            ("limits_invalid", {"quota_global": 0}),
            ("limits_invalid", {"quota_per_guest": 10001}),
            ("limits_invalid", {"quota_per_guest": True}),
            ("limits_invalid", {"quota_per_network": 0}),
            ("limits_invalid", {"quota_window_seconds": 59}),
            ("limits_invalid", {"quota_network_window_seconds": 59}),
            ("limits_invalid", {"session_per_network": 0}),
            # Sessions nest like turns: guest, network, site.
            ("session_limits_invalid", {"session_per_network": 9}),
            ("session_limits_invalid", {"session_global": 39}),
            (
                "session_limits_invalid",
                {"session_per_guest": 50, "session_per_network": 45},
            ),
            # One network may start at most a quarter of the site's sessions.
            ("session_limits_invalid", {"session_global": 159}),
            ("observability_access_invalid", {"observability_access": 1}),
            ("fields", {"trace_root": "/fixture"}),
            ("fields", {"loopback_port": 18084}),
        ):
            self.rejects(code, **settings)

    def test_abuse_allowlist_uses_nginx_address_families(self):
        for cidr in (
            "2001:db8::/63",
            "fe80::%fixture/64",
            "::ffff:192.0.2.5/128",
            "::ffff:c000:200/120",
        ):
            self.rejects("abuse_allowlist", abuse_allowlist=[cidr])
        cidrs = ["192.0.2.0/24", "2001:db8::/64"]
        policy = validate_entry_policy({"abuse_allowlist": cidrs})
        self.assertEqual(tuple(cidrs), policy["abuse_allowlist"])

    def test_every_api_route_requires_cookie_identity(self):
        found = routes()
        api = [
            route
            for route in found.values()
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
            for name, route in found.items()
            if route["uri"] in ("/*", "/api/*")
        }
        self.assertEqual(wildcard_routes, {"public-not-found"})
        fallback = found["public-not-found"]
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
        turn = routes()["turn"]["plugins"]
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
        adapter = entry()["depositar_identity.lua"]
        self.assertIn("ctx.depositar_challenge", adapter)
        self.assertIn("ctx.depositar_challenge", before["functions"][0])
        public_before = routes()["public-home"]["plugins"][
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
        counter = routes()["turn"]["plugins"]["limit-count"]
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
        changed = routes(quota_global=400)["turn"]["plugins"]["limit-count"]
        self.assertEqual(400, changed["rules"][2]["count"])
        self.assertIn("limit-count", routes()["session-create"]["plugins"])
        self.assertNotIn("limit-count", routes()["session-delete"]["plugins"])
        # One overview per committed turn: the turn quota bounds it.
        self.assertNotIn("limit-count", routes()["overview"]["plugins"])

    def test_apisix_has_no_admin_api_and_no_access_log(self):
        config = json.loads(entry()["config.yaml"])
        self.assertFalse(config["apisix"]["enable_admin"])
        self.assertFalse(config["apisix"]["enable_control"])
        self.assertFalse(config["nginx_config"]["http"]["enable_access_log"])

    def test_header_and_io_budgets_reach_the_apisix_nginx_template(self):
        nginx = json.loads(entry()["config.yaml"])["nginx_config"]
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
            ("public-opensearch", "/opensearch.xml", ["GET", "HEAD"]),
            ("public-robots", "/robots.txt", ["GET", "HEAD"]),
            ("public-security", "/.well-known/security.txt", ["GET", "HEAD"]),
            ("public-social-preview", "/social-preview.png", ["GET", "HEAD"]),
            ("public-catalog-page", "/catalog", ["GET", "HEAD"]),
            ("public-source", "/source", ["GET", "HEAD"]),
            ("public-dataset", "/dataset/*", ["GET", "HEAD"]),
            (
                "public-catalog-guide",
                "/skills/ckan-catalog/SKILL.md",
                ["GET", "HEAD"],
            ),
            (
                "public-catalog-program",
                "/skills/ckan-catalog/catalog.py",
                ["GET", "HEAD"],
            ),
            ("public-catalog", "/catalog.sqlite.gz", ["GET", "HEAD"]),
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
        text = entry()["apisix.yaml"]
        self.assertTrue(text.endswith("#END\n"))
        found = json.loads(text.removesuffix("#END\n"))["routes"]
        for route in found:
            headers = route["plugins"]["response-rewrite"]["headers"]["set"]
            with self.subTest(route=route["id"]):
                if route["id"] == "public-assets":
                    self.assertNotIn("Cache-Control", headers)
                else:
                    self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(
            [(route["id"], route["uri"], route["methods"]) for route in found],
            expected,
        )

    def test_upstream_pool_expires_before_frontend_closes_idle_connections(
        self,
    ):
        repo_root = repository_root()
        frontend = (
            repo_root / "deploy/config/web-nginx/http.conf"
        ).read_text()
        timeout = re.search(
            r"^\s*keepalive_timeout\s+(\d+)s\s*;", frontend, re.M
        )
        self.assertIsNotNone(timeout)
        frontend_timeout = int(timeout[1])

        for name, route in routes().items():
            with self.subTest(route=name):
                upstream = route["upstream"]
                self.assertEqual("https", upstream["scheme"])
                node = f"web-nginx:{gateway_config.PUBLIC_GATEWAY_PORT}"
                self.assertEqual({node: 1}, upstream["nodes"])
                idle_timeout = upstream["keepalive_pool"]["idle_timeout"]
                self.assertEqual(idle_timeout, 4)
                self.assertLess(idle_timeout, frontend_timeout)

    def test_session_management_routes_authenticate_without_quota(self):
        found = routes()
        for identifier, method, reference in (
            ("session-status", "GET", "access"),
            ("session-withdraw", "PATCH", "session-delete"),
        ):
            with self.subTest(route=identifier):
                route = found[identifier]
                self.assertEqual(route["uri"], "/api/session")
                self.assertEqual(route["methods"], [method])
                plugins = route["plugins"]
                self.assertEqual(plugins, found[reference]["plugins"])
                self.assertNotIn("limit-count", plugins)
                self.assertNotIn("depositar-quota-response", plugins)
                self.assertNotIn("depositar-quota-refund", plugins)
                self.assertEqual(plugins["limit-req"]["rate"], 10)
                self.assertEqual(plugins["limit-req"]["burst"], 40)
                self.assertFalse(plugins["limit-req"]["allow_degradation"])

    def test_counted_routes_hide_shared_counts_from_browsers(self):
        # Each counted route strips the site's, pool's and network's
        # remaining counts; only guest-mode turns rename a native
        # quota failure, as before.
        self.assertEqual(
            {
                identifier: route["plugins"]["depositar-quota-response"]
                for identifier, route in routes().items()
                if "depositar-quota-response" in route["plugins"]
            },
            {
                "session-create": {"translate": False},
                "turn": {"translate": True},
            },
        )

    def test_only_counted_requests_can_return_their_reservation(self):
        assets, found = entry(), routes()
        # A busy turn, or a session the website had no room for,
        # releases exactly the counts its own route made.
        for identifier in ("turn", "session-create"):
            plugins = found[identifier]["plugins"]
            self.assertEqual(
                plugins["depositar-quota-refund"]["counters"],
                [rule["key"] for rule in plugins["limit-count"]["rules"]],
            )
        self.assertEqual(
            [
                identifier
                for identifier, route in found.items()
                if "depositar-quota-refund" in route["plugins"]
            ],
            ["session-create", "turn"],
        )
        self.assertIn(
            "depositar-quota-refund",
            json.loads(assets["config.yaml"])["plugins"],
        )
        # A browser's nonce, proof or source network never reaches
        # the website.
        for route in found.values():
            function = route["plugins"]["serverless-pre-function"][
                "functions"
            ][0]
            # Every browser X-Depositar-* header is dropped.
            self.assertIn(
                "string.sub(name, 1, 12) == 'x-depositar-'", function
            )
        self.assertIn(
            'name = "depositar-quota-refund"',
            assets["depositar-quota-refund.lua"],
        )
        # The refund uses only commands the gateway user already has.
        self.assertIn(
            "+eval +evalsha +pttl +set +incrby",
            assets["redis-start.sh"],
        )

    def test_speed_limit_precedes_quota_only_on_counted_routes(self):
        for identifier, route in routes().items():
            plugins = route["plugins"]
            meta = plugins["limit-req"]["_meta"]
            with self.subTest(route=identifier):
                # A burst within the limit passes without a wait.
                self.assertTrue(plugins["limit-req"]["nodelay"])
                self.assertEqual(
                    meta["error_response"], {"error": {"code": "rate_limited"}}
                )
                if "limit-count" in plugins:
                    self.assertGreater(meta["priority"], 1002)
                else:
                    self.assertNotIn("priority", meta)

    def test_default_limits_count_guest_network_and_site(self):
        for route, counts in (
            ("turn", ("$http_x_depositar_turn_limit", 60, 300)),
            ("session-create", (10, 40, 1000)),
        ):
            rules = routes()[route]["plugins"]["limit-count"]["rules"]
            self.assertEqual(
                list(zip(("Individual", "Network", "Global"), counts)),
                [(rule["header_prefix"], rule["count"]) for rule in rules],
            )
        # A challenge is cheap, so one network cannot start every session.
        self.assertTrue(
            rules[1]["key"].startswith(
                "network:$http_x_depositar_network_key:"
            )
        )
        for rule in rules:
            self.assertEqual(
                rule["time_window"], "$http_x_depositar_session_ttl"
            )

    def test_apisix_trusts_only_the_edge_in_its_own_pod(self):
        config = json.loads(entry()["config.yaml"])
        self.assertEqual(
            ["127.0.0.1"], config["nginx_config"]["http"]["real_ip_from"]
        )
        # The adapter refuses a request still from a proxy or a container.
        decoded = self.identity_options()
        self.assertEqual(
            ["127.0.0.1/32", "203.0.113.0/25"],
            decoded["internal_networks"],
        )

    def identity_options(self, **settings):
        (options,) = {
            route["plugins"]["serverless-post-function"]["functions"][0]
            for route in routes(**settings).values()
            if "serverless-post-function" in route["plugins"]
        }
        return json.loads(
            json.loads(options.split("decode(", 1)[1].rsplit("))", 1)[0])
        )

    def test_anonymous_api_requests_are_rate_limited_per_network(self):
        for identifier, route in routes().items():
            limit = route["plugins"]["limit-req"]
            with self.subTest(route=identifier):
                if identifier == "public-assets":
                    # Opening a page takes about ten fixed files at once.
                    self.assertEqual(
                        (limit["key"], limit["rate"], limit["burst"]),
                        ("remote_addr", 20, 120),
                    )
                elif identifier.startswith("public-"):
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

    def test_each_rule_window_may_differ_but_limits_must_nest(self):
        accepted = (
            {},
            # A personal burst window inside the hourly network allowance.
            {"quota_guest_window_seconds": 600},
            # Each shorter global window fits within one network window.
            {"quota_global_window_seconds": 600},
            # A two-hour personal allowance may exceed one network hour.
            {
                "quota_per_guest": 100,
                "quota_guest_window_seconds": 7200,
            },
            {"quota_per_guest": 60},
            # One network may use up to a quarter of the site's turns.
            {"quota_per_network": 75},
        )
        for extra in accepted:
            with self.subTest(accepted=extra):
                validate_entry_policy(extra)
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
                "quota_guest_window_seconds": 7200,
            },
        ):
            self.rejects("network_limits_invalid", **extra)
        turn = routes(quota_global_window_seconds=600)["turn"]["plugins"]
        rules = turn["limit-count"]["rules"]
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
            settings = {
                "quota_network_window_seconds": network,
                "quota_global_window_seconds": site,
            }
            validate_entry_policy({**settings, "quota_per_network": limit})
            self.rejects(
                "network_limits_invalid",
                **settings,
                quota_per_network=limit + 1,
            )

    def test_tightened_network_share_uses_the_same_window_bound(self):
        settings = {
            "quota_network_window_seconds": 1800,
            "quota_per_network": 37,
        }
        tightened = {name: QUOTA_DEFAULTS[name] for name in CEILINGS}
        tightened.update(quota_global=240, quota_per_network=30)
        validate_entry_policy({**settings, "tightened_quotas": tightened})
        self.rejects(
            "network_limits_invalid",
            **settings,
            tightened_quotas={**tightened, "quota_per_network": 31},
        )


if __name__ == "__main__":
    unittest.main()
