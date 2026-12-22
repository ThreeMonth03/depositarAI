"""Free capacity and failure diagnostics for product bridges."""

import os
import subprocess
import unittest
from ipaddress import IPv4Network
from unittest.mock import patch

import pytest

from search.operations.shared import network_pool
from tests.deployment.network_fixtures import NetworkCommands

pytestmark = pytest.mark.integration


class PublishingSubnetTests(unittest.TestCase):
    def test_search_wraps_and_skips_a_partially_reserved_block(self):
        selected = network_pool.publishing_subnet(
            "192.168.255.240/28", ("192.168.0.8/29",)
        )
        self.assertEqual(IPv4Network("192.168.0.16/28"), selected)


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

    def test_host_route_reduces_the_free_capacity(self):
        self.routes.return_value = [IPv4Network("10.254.0.0/24")]
        self.assertEqual(
            {"total": 4, "remaining": 0},
            network_pool.capacity(self.docker.call)["product"],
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
