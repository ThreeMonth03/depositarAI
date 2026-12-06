"""One native quota namespace and a small adapter with no admission
algorithm.
"""

import json
from types import SimpleNamespace
import unittest

from search.operations.deployment.public_entry.identity import render_identity
from search.operations.deployment.public_entry.quota import (
    render_counter,
    render_refund,
)


def policy(**changes):
    return SimpleNamespace(
        **{
            "access_mode": "mixed",
            "public_origin": "https://public.example.org",
            "oidc_issuer": "https://identity.example.org",
            "oidc_client_id": "depositar-test",
            "quota_per_guest": 3,
            "quota_per_account": 10,
            "quota_guest_pool": 20,
            "quota_user_pool": 80,
            "quota_global": 100,
            "quota_window_seconds": 86400,
            "session_limit": 10,
            "session_window_seconds": 3600,
            **changes,
        }
    )


def adapter_options(config):
    rendered = render_identity(config)
    marker = "require('cjson.safe').decode("
    return json.loads(json.loads(rendered.split(marker, 1)[1][:-2]))


class AdapterRenderingTests(unittest.TestCase):
    def test_adapter_passes_only_public_policy_to_the_lua_module(self):
        options = adapter_options(policy(oidc_client_id='quoted"client'))
        self.assertEqual(options["client_id"], 'quoted"client')
        self.assertEqual(options["quota_per_guest"], 3)
        self.assertEqual(options["quota_user_pool"], 80)
        self.assertFalse(options["redirect"])
        self.assertEqual(len(options["bucket"]), 64)
        self.assertFalse(any("secret" in field for field in options))

    def test_mixed_native_rules_share_one_global_key_across_principals(self):
        config = render_counter(policy())
        individual, pool, total = config["rules"]
        self.assertEqual(individual["count"], "$http_x_depositar_turn_limit")
        self.assertEqual(pool["count"], "$http_x_depositar_quota_pool_limit")
        self.assertEqual(total["count"], 100)
        self.assertNotIn("principal", total["key"])
        self.assertNotIn("subject", total["key"])
        self.assertIn("principal_kind", individual["key"])
        self.assertIn("principal_kind", pool["key"])
        self.assertEqual(len({rule["key"] for rule in config["rules"]}), 3)
        for rule, name in zip(
            config["rules"], ("individual", "pool", "global")
        ):
            # Each rule counts in its own window and names it in its key.
            self.assertTrue(
                rule["key"].endswith(":$http_x_depositar_" + name + "_period")
            )
            self.assertEqual(
                rule["time_window"], "$http_x_depositar_" + name + "_ttl"
            )
        self.assertFalse(config["allow_degradation"])
        self.assertEqual(config["sync_interval"], -1)

    def test_session_admission_does_not_reuse_turn_counters(self):
        rules = render_counter(policy(), session=True)["rules"]
        self.assertEqual(len(rules), 2)
        self.assertEqual([rule["count"] for rule in rules], [10, 100])
        self.assertTrue(all("session_period" in rule["key"] for rule in rules))
        self.assertTrue(
            all(
                rule["time_window"] == "$http_x_depositar_session_ttl"
                for rule in rules
            )
        )

    def test_refund_names_exactly_the_turn_counters_in_rule_order(self):
        for mode in ("mixed", "login_required", "anonymous"):
            with self.subTest(mode=mode):
                config = policy(access_mode=mode, quota_per_network=60)
                counter = render_counter(config)
                refund = render_refund(config)
                self.assertEqual(
                    refund["counters"],
                    [rule["key"] for rule in counter["rules"]],
                )
                # The plugin checks the last counter against limit-count's
                # own record of the key it counted.
                self.assertTrue(refund["counters"][-1].startswith("global:"))
                # Each key names its own window, so a release after that
                # window rolls over cannot reach the next window's counts.
                for key in refund["counters"]:
                    rule = key.split(":", 1)[0]
                    self.assertTrue(
                        key.endswith(":$http_x_depositar_" + rule + "_period")
                    )
                if mode == "anonymous":
                    self.assertIn(
                        "network:$http_x_depositar_network_key:",
                        refund["counters"][1],
                    )
                for field in (
                    "redis_host",
                    "redis_port",
                    "redis_username",
                    "redis_timeout",
                ):
                    self.assertEqual(refund[field], counter[field])
                self.assertNotIn("redis_password", refund)

    def test_login_required_keeps_account_global_limits_without_pool(
        self,
    ):
        rules = render_counter(
            policy(access_mode="login_required", quota_global=4)
        )["rules"]
        self.assertEqual(
            [rule["header_prefix"] for rule in rules], ["Individual", "Global"]
        )
        self.assertEqual(rules[-1]["count"], 4)

    def test_anonymous_counts_guest_network_and_global_without_a_pool(self):
        config = policy(
            access_mode="anonymous",
            quota_per_guest=20,
            quota_per_network=60,
            quota_global=300,
            quota_window_seconds=3600,
            quota_global_window_seconds=600,
            trusted_proxy_cidrs=("10.253.250.49/32",),
            network_subnets={"website": "10.253.250.0/28"},
        )
        individual, network, total = render_counter(config)["rules"]
        self.assertEqual(
            [rule["header_prefix"] for rule in (individual, network, total)],
            ["Individual", "Network", "Global"],
        )
        self.assertEqual(individual["count"], "$http_x_depositar_turn_limit")
        self.assertEqual(network["count"], 60)
        self.assertEqual(total["count"], 300)
        # Redis keeps counter keys on disk, so they name an HMAC of the
        # network, never the network itself.
        self.assertEqual(
            network["key"],
            "network:$http_x_depositar_network_key:"
            "$http_x_depositar_quota_bucket:$http_x_depositar_network_period",
        )
        # The network key names no principal: every guest there shares it.
        self.assertNotIn("subject", network["key"])
        options = adapter_options(config)
        self.assertEqual(
            options["windows"],
            {
                "Individual": 3600,
                "Network": 3600,
                "Global": 600,
                "Session": 3600,
            },
        )
        self.assertEqual(options["access_mode"], "anonymous")
        self.assertEqual(
            options["internal_networks"],
            ["10.253.250.49/32", "10.253.250.0/28"],
        )
        # A guest's cookie lasts as long as the challenge pass it came from.
        self.assertEqual(options["guest_lifetime_seconds"], 86400)
        for absent in (
            "issuer",
            "client_id",
            "quota_per_account",
            "quota_guest_pool",
            "quota_user_pool",
        ):
            self.assertNotIn(absent, options)

    def test_login_modes_keep_their_window_and_guest_lifetime(self):
        options = adapter_options(
            policy(quota_window_seconds=7200, quota_pool_window_seconds=3600)
        )
        self.assertEqual(
            options["windows"],
            {
                "Individual": 7200,
                "Pool": 3600,
                "Global": 7200,
                "Session": 3600,
            },
        )
        self.assertEqual(options["guest_lifetime_seconds"], 7200)
        self.assertEqual(options["access_mode"], "mixed")
        required = adapter_options(policy(access_mode="login_required"))
        # Only the guest-only mode refuses internal client addresses.
        self.assertNotIn("internal_networks", required)
        self.assertEqual(required["access_mode"], "login_required")
        self.assertEqual(
            set(required["windows"]), {"Individual", "Global", "Session"}
        )
