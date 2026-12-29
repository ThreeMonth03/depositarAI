"""Check the network names that the entrance and website share."""

import tempfile
import unittest
from pathlib import Path

from depositarai.website_backend.identity import EdgeIdentity, client_network
from depositarai.website_backend.sessions import SessionError
from tests.support.private_files import private_text
from tests.support.public_entry.networks import CLIENT_NETWORKS, REFUSED
from tests.support.web_support import EDGE_KEY, public_headers


class ClientNetworkContractTests(unittest.TestCase):
    """The website accepts exactly the networks the entrance reports.

    The entrance's real identity adapter must produce the same samples; see
    tests.integration.public_entry.test_identity_adapter.
    """

    def test_every_reported_network_is_accepted_unchanged(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        secret = private_text(root / "edge-key", EDGE_KEY + "\n")
        identity = EdgeIdentity(secret)
        for address, network in CLIENT_NETWORKS:
            header = [(b"x-depositar-client-network", network.encode())]
            with self.subTest(address=address):
                self.assertEqual(client_network(header), network)
                headers = [
                    (name.lower().encode(), value.encode())
                    for name, value in public_headers(
                        kind="guest", mode="anonymous"
                    ).items()
                    if name != "X-Depositar-Client-Network"
                ]
                access = identity.authenticate(headers + header)
                self.assertEqual(access.network, network)
                # The guest-only entrance must report the network.
                with self.assertRaises(SessionError):
                    identity.authenticate(headers)

    def test_an_interface_name_cannot_give_one_network_another_key(self):
        for zone in ("a", "b"):
            with self.assertRaises(ValueError):
                client_network(
                    [
                        (
                            b"x-depositar-client-network",
                            f"fe80::%{zone}/48".encode(),
                        )
                    ]
                )

    def test_other_networks_are_refused(self):
        for value in REFUSED:
            with (
                self.subTest(value=value),
                self.assertRaises(ValueError),
            ):
                client_network(
                    [(b"x-depositar-client-network", value.encode())]
                )
