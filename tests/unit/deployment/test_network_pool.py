"""Allocation, capacity and failure diagnostics for product bridges."""

import json
import os
import subprocess
import unittest
from ipaddress import IPv4Address, IPv4Network
from unittest.mock import patch

import pytest

from search.operations import cli
from search.operations.shared import network_pool
from tests.unit.deployment.network_fixtures import NetworkCommands

pytestmark = pytest.mark.integration


class HostRoutesTests(unittest.TestCase):
    def test_only_the_known_bridges_connected_and_local_routes_are_excluded(
        self,
    ):
        identifier = "a" * 64
        subnet = "10.254.0.0/28"
        gateway = "10.254.0.1"
        device = "br-" + identifier[:12]
        own = {
            "dev": device,
            "protocol": "kernel",
            "prefsrc": gateway,
        }
        connected = {**own, "dst": subnet, "scope": "link"}
        local = {**own, "table": "local", "type": "local", "scope": "host"}
        routes = [
            {"dst": "default", "dev": "eth0"},
            connected,
            {**connected, "dev": "eth0"},
            {**local, "dst": gateway},
            {
                **local,
                "type": "broadcast",
                "scope": "link",
                "dst": "10.254.0.15",
            },
            {**local, "dst": "10.254.0.2"},
            {**connected, "dst": "10.254.0.3", "protocol": "static"},
            {**connected, "dst": "10.254.0.4", "protocol": "boot"},
        ]
        result = subprocess.CompletedProcess(
            [], 0, stdout=json.dumps(routes).encode()
        )
        with patch.object(network_pool.subprocess, "run", return_value=result):
            self.assertEqual(
                [
                    IPv4Network(subnet),
                    IPv4Network("10.254.0.2/32"),
                    IPv4Network("10.254.0.3/32"),
                    IPv4Network("10.254.0.4/32"),
                ],
                network_pool._host_routes(
                    (
                        network_pool._FixedBridge(
                            identifier,
                            IPv4Network(subnet),
                            IPv4Address(gateway),
                        ),
                    )
                ),
            )


class PublishingSubnetTests(unittest.TestCase):
    def test_search_wraps_and_skips_a_partially_reserved_block(self):
        selected = network_pool.publishing_subnet(
            "192.168.255.240/28", ("192.168.0.8/29",)
        )
        self.assertEqual(IPv4Network("192.168.0.16/28"), selected)


def network(name, *, subnet=None, external=False):
    policy = {"name": name, "internal": True}
    if external:
        policy["external"] = True
    if subnet:
        policy["ipam"] = {"config": [{"subnet": subnet}]}
    return policy


def compose(**networks):
    return {"name": "network-fixture", "networks": networks}


class NetworkPoolTests(unittest.TestCase):
    def setUp(self):
        self.pool = "10.254.0.0/26"
        environment = patch.dict(
            os.environ, {network_pool.POOL_VARIABLE: self.pool}
        )
        environment.start()
        self.addCleanup(environment.stop)
        self.docker = NetworkCommands()
        self.routes = self.docker.mock_routes(self)

    def test_fresh_roles_get_repeatable_distinct_addresses_in_the_pool(self):
        plan = compose(
            website=network("fixture_website"),
            ranking=network("fixture_ranking"),
            catalog=network("existing_catalog", external=True),
        )
        self.docker.add("unrelated", "10.254.0.16/28")
        before = network_pool.capacity(self.docker.call)
        snapshots = []
        for _ in range(2):
            with network_pool.provision(self.docker.call, plan):
                pass
            snapshots.append(dict(self.docker.rows))
            for identifier, row in snapshots[-1].items():
                if row["name"].startswith("fixture"):
                    self.docker.call(["network", "rm", identifier])
        self.assertEqual(snapshots[0], snapshots[1])
        self.assertEqual(
            {"fixture_website", "fixture_ranking", "unrelated"},
            {row["name"] for row in snapshots[0].values()},
        )
        for row in snapshots[0].values():
            subnet = IPv4Network(row["ipam"][0]["Subnet"])
            self.assertEqual(28, subnet.prefixlen)
            self.assertTrue(subnet.subnet_of(IPv4Network(self.pool)))
        self.assertEqual(
            before["docker_default"],
            network_pool.capacity(self.docker.call)["docker_default"],
        )

    def test_pinned_overlap_and_name_conflict_refuse_before_creation(self):
        self.docker.add("stranger", "10.254.0.16/28")
        for spec in (
            network("fixture", subnet="10.254.0.16/29"),
            network("stranger"),
        ):
            with self.subTest(spec=spec):
                with self.assertRaisesRegex(
                    network_pool.NetworkPoolError, "^network_subnet_conflict$"
                ):
                    with network_pool.provision(
                        self.docker.call, compose(owned=spec)
                    ):
                        self.fail("admitted conflicting network")
                self.assertEqual(
                    {"stranger"},
                    {row["name"] for row in self.docker.rows.values()},
                )

    def test_exhausted_pool_never_leaves_a_partial_network(self):
        self.docker.add("occupied", "10.254.0.0/27")
        self.docker.add("other", "10.254.0.32/28")
        with self.assertRaisesRegex(
            network_pool.NetworkPoolError, "^network_pool_exhausted$"
        ):
            with network_pool.provision(
                self.docker.call,
                compose(first=network("first"), second=network("second")),
            ):
                self.fail("admitted exhausted pool")
        self.assertEqual(2, len(self.docker.rows))

    def test_replacement_excludes_only_the_proven_retiring_bridge(self):
        subnet = "10.254.0.16/28"
        retiring = self.docker.add("old", subnet)
        gateway = "10.254.0.17"
        self.docker.rows[retiring]["ipam"][0]["Gateway"] = gateway
        plan = compose(ingress=network("old", subnet=subnet))
        with self.assertRaisesRegex(
            network_pool.NetworkPoolError, "network_subnet_conflict"
        ):
            network_pool.preflight(self.docker.call, plan)
        checks = network_pool.preflight(
            self.docker.call, plan, retiring=(retiring,)
        )
        self.assertEqual(subnet, checks["ingress"][1]["subnet"])
        self.routes.assert_called_with(
            [
                network_pool._FixedBridge(
                    retiring, IPv4Network(subnet), IPv4Address(gateway)
                )
            ]
        )
        self.routes.return_value = [IPv4Network(subnet)]
        with self.assertRaisesRegex(
            network_pool.NetworkPoolError, "network_subnet_conflict"
        ):
            network_pool.preflight(
                self.docker.call, plan, retiring=(retiring,)
            )
        self.assertEqual({retiring}, set(self.docker.rows))

    def test_retiring_bridge_does_not_release_publishing_reservation(self):
        subnet = "10.254.0.16/28"
        retiring = self.docker.add("old", subnet)
        with self.assertRaisesRegex(
            network_pool.NetworkPoolError, "^network_subnet_conflict$"
        ):
            network_pool.preflight(
                self.docker.call,
                compose(ingress=network("old", subnet=subnet)),
                reserved=(subnet,),
                retiring=(retiring,),
            )

    def test_reused_bridge_rejects_an_unrelated_host_route(self):
        subnet = "10.254.0.16/28"
        bridge = self.docker.add("current_gateway", subnet)
        network_pool.preflight_retained(self.docker.call, (bridge,))
        self.routes.return_value = [IPv4Network(subnet)]
        with self.assertRaisesRegex(
            network_pool.NetworkPoolError, "^network_subnet_conflict$"
        ):
            network_pool.preflight_retained(self.docker.call, (bridge,))

    def test_host_route_alone_reduces_capacity_and_blocks_both_allocations(
        self,
    ):
        self.routes.return_value = [IPv4Network("10.254.0.0/24")]
        self.assertEqual(
            {"total": 4, "remaining": 0},
            network_pool.capacity(self.docker.call)["product"],
        )
        for spec, code in (
            (network("dynamic"), "network_pool_exhausted"),
            (
                network("fixed", subnet="10.254.0.0/28"),
                "network_subnet_conflict",
            ),
        ):
            with self.subTest(spec=spec):
                with self.assertRaisesRegex(
                    network_pool.NetworkPoolError, code
                ):
                    with network_pool.provision(
                        self.docker.call, compose(owned=spec)
                    ):
                        self.fail("admitted a bridge overlapping a host route")
        self.assertEqual({}, self.docker.rows)

    def test_concurrent_claim_is_closed_and_only_created_network_rolls_back(
        self,
    ):
        def race(name, subnet):
            if name == "second":
                self.docker.add("other", subnet)

        self.docker.fail_create = race
        with self.assertRaises(network_pool.NetworkPoolError) as raised:
            with network_pool.provision(
                self.docker.call,
                compose(first=network("first"), second=network("second")),
            ):
                self.fail("admitted a daemon race")
        self.assertEqual(
            "network_subnet_conflict",
            cli._operator_error_code(raised.exception, "start-index"),
        )
        self.assertEqual(
            {"other"}, {row["name"] for row in self.docker.rows.values()}
        )

    def test_capacity_counts_each_partially_occupied_block_once(self):
        self.docker.defaults = [{"Base": "172.30.0.0/16", "Size": 20}]
        for name, subnet in (
            ("small", "172.30.0.0/28"),
            ("same", "172.30.0.16/28"),
            ("wide", "172.30.32.0/19"),
            ("product", "10.254.0.4/30"),
        ):
            self.docker.add(name, subnet)
        self.assertEqual(
            {
                "docker_default": {"total": 16, "remaining": 13},
                "product": {"total": 4, "remaining": 3},
            },
            network_pool.capacity(self.docker.call),
        )

    def test_product_pool_must_be_disjoint_from_daemon_default_pool(self):
        self.docker.defaults = [{"Base": self.pool, "Size": 28}]
        with self.assertRaisesRegex(
            network_pool.NetworkPoolError, "^network_pool_invalid$"
        ):
            network_pool.capacity(self.docker.call)

    def test_capacity_discards_contained_and_duplicate_default_pools(self):
        self.docker.defaults = [
            {"Base": "172.30.0.0/17", "Size": 20},
            {"Base": "172.30.0.0/16", "Size": 20},
            {"Base": "172.30.0.0/16", "Size": 21},
        ]
        self.assertEqual(
            {"total": 16, "remaining": 16},
            network_pool.capacity(self.docker.call)["docker_default"],
        )


class HostRouteTests(unittest.TestCase):
    def test_ipv4_route_query_excludes_only_the_default_destination(self):
        result = subprocess.CompletedProcess(
            [],
            0,
            b'[{"dst":"default"},{"dst":"0.0.0.0/0"},'
            b'{"dst":"10.254.0.0/24"},{"dst":"10.254.1.2"}]',
        )
        with patch.object(
            network_pool.subprocess, "run", return_value=result
        ) as run:
            self.assertEqual(
                [IPv4Network("10.254.0.0/24"), IPv4Network("10.254.1.2/32")],
                network_pool._host_routes(),
            )
        self.assertEqual(
            ["ip", "-j", "-4", "route", "show", "table", "all"],
            run.call_args.args[0],
        )

    def test_remote_docker_context_cannot_use_local_routes(self):
        with self.assertRaisesRegex(
            network_pool.NetworkPoolError, "^network_pool_inventory_failed$"
        ):
            network_pool.require_local_daemon(
                lambda args: "ssh://example.test"
            )
