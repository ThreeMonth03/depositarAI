"""Opt-in pinned OpenResty adapter checks without networks, Redis or a GPU."""

import ipaddress
import json
import os
from pathlib import Path
import subprocess
import unittest

from search.operations.deployment.public_entry.profile import APISIX_IMAGE


ROOT = Path(__file__).resolve().parents[3]
CLIENTS = (
    "203.0.113.77",
    "255.255.255.255",
    "::ffff:198.51.100.9",
    "2001:db8:abcd:12ff:1::5",
    "2001:DB8:abcd:ff::1",
    "2001:db8:0:ff::1",
    "2001:0:0:1234::1",
    "ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff",
    "::1",
)


def client_network(address):
    """The network the website parses: IPv4 /24 or IPv6 /56 as Python
    prints it.
    """
    value = ipaddress.ip_address(address)
    if value.version == 6 and value.ipv4_mapped is not None:
        value = value.ipv4_mapped
    prefix = 24 if value.version == 4 else 56
    return str(ipaddress.ip_network((value, prefix), strict=False))


@unittest.skipUnless(
    os.environ.get("DEPOSITAR_TEST_PUBLIC_ENTRY_RUNTIME") == "1",
    "explicit isolated Docker opt-in required",
)
class IdentityAdapterRuntimeTests(unittest.TestCase):
    def test_real_lua_identity_and_bounded_quota_response(self):
        networks = [[client, client_network(client)] for client in CLIENTS]
        # The website accepts only a canonical network of at most 64
        # characters; the adapter must produce exactly these.
        for _, network in networks:
            self.assertEqual(
                str(ipaddress.ip_network(network, strict=True)), network
            )
            self.assertLessEqual(len(network), 64)
        result = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--pull",
                "never",
                "--runtime",
                "runc",
                "--network",
                "none",
                "--cpus",
                "0.5",
                "--memory",
                "256m",
                "--memory-swap",
                "256m",
                "--pids-limit",
                "32",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,nodev,size=16m",
                "--env",
                "NVIDIA_VISIBLE_DEVICES=void",
                "--env",
                "DEPOSITAR_EDGE_KEY=" + "d" * 64,
                "--env",
                "DEPOSITAR_GUEST_SESSION_SECRET=" + "b" * 64,
                "--env",
                "DEPOSITAR_TEST_NETWORKS=" + json.dumps(networks),
                "--mount",
                f"type=bind,src={ROOT},dst=/source,readonly",
                "--entrypoint",
                "/usr/local/openresty/bin/resty",
                APISIX_IMAGE,
                "-I",
                "/usr/local/apisix",
                "-I",
                "/usr/local/apisix/deps/share/lua/5.1",
                "/source/tests/integration/public_entry/identity_adapter_contract.lua",
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        self.assertIn("Lua contracts passed", result.stdout)
