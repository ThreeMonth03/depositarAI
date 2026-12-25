"""One native quota namespace and a small adapter with no admission
algorithm.
"""

import json
import unittest
from types import SimpleNamespace

from depositarai.operations.deployment.public_entry.identity import (
    render_identity_policy,
)
from depositarai.operations.deployment.public_entry.quota import (
    render_counter,
    render_refund,
)


def policy(**changes):
    return SimpleNamespace(
        **{
            "public_origin": "https://public.example.org",
            "trusted_proxy_cidrs": ("127.0.0.1/32",),
            "network_subnets": {},
            "quota_per_guest": 3,
            "quota_per_network": 25,
            "quota_global": 100,
            "session_per_network": 25,
            "session_global": 100,
            "quota_window_seconds": 86400,
            "quota_guest_window_seconds": None,
            "quota_network_window_seconds": None,
            "quota_global_window_seconds": None,
            "session_per_guest": 10,
            "session_window_seconds": 3600,
            **changes,
        }
    )


def adapter_options(config):
    rendered = render_identity_policy(
        config,
        config.public_origin,
        (*config.trusted_proxy_cidrs, *config.network_subnets.values()),
    )
    marker = "require('cjson.safe').decode("
    return json.loads(json.loads(rendered.split(marker, 1)[1][:-2]))


class AdapterRenderingTests(unittest.TestCase):
    def test_guest_window_reaches_the_individual_counter(self):
        options = adapter_options(policy(quota_guest_window_seconds=600))
        self.assertEqual(options["windows"]["Individual"], 600)
        self.assertEqual(options["windows"]["Network"], 86400)
        self.assertEqual(options["windows"]["Global"], 86400)

    def test_adapter_passes_only_public_policy_to_the_lua_module(self):
        options = adapter_options(policy())
        self.assertEqual(options["quota_per_guest"], 3)
        self.assertEqual(options["internal_networks"], ["127.0.0.1/32"])
        self.assertEqual(options["guest_lifetime_seconds"], 86400)
        self.assertEqual(len(options["bucket"]), 64)
        self.assertFalse(any("secret" in field for field in options))

    def test_native_rules_share_one_global_key_across_guests(self):
        config = render_counter(policy())
        individual, network, total = config["rules"]
        self.assertEqual(individual["count"], "$http_x_depositar_turn_limit")
        self.assertEqual(network["count"], 25)
        self.assertEqual(total["count"], 100)
        self.assertNotIn("principal", total["key"])
        self.assertNotIn("subject", total["key"])
        self.assertIn("principal_kind", individual["key"])
        self.assertIn("$http_x_depositar_network_key", network["key"])
        self.assertEqual(len({rule["key"] for rule in config["rules"]}), 3)
        for rule, name in zip(
            config["rules"], ("individual", "network", "global")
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
        self.assertEqual(len(rules), 3)
        self.assertEqual([rule["count"] for rule in rules], [10, 25, 100])
        self.assertTrue(all("session_period" in rule["key"] for rule in rules))
        self.assertTrue(
            all(
                rule["time_window"] == "$http_x_depositar_session_ttl"
                for rule in rules
            )
        )

    def test_refund_names_exactly_the_turn_counters_in_rule_order(self):
        config = policy()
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

    def test_anonymous_counts_guest_network_and_global_without_a_pool(self):
        config = policy(
            quota_per_guest=20,
            quota_per_network=60,
            quota_global=300,
            quota_window_seconds=3600,
            quota_guest_window_seconds=1800,
            quota_network_window_seconds=2700,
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
                "Individual": 1800,
                "Network": 2700,
                "Global": 600,
                "Session": 3600,
            },
        )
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
