"""Check the principal, policy limits and refund proof at the entrance."""

import unittest

from depositarai.website_backend.identity import (
    EdgeIdentity,
    Principal,
    private_edge_peer,
)
from depositarai.website_backend.sessions import SessionError
from tests.support.web_support import ALICE, EDGE_KEY, public_headers

from .fixtures import NONCE, PROOF


class PrincipalTests(unittest.TestCase):
    def test_only_private_ipv4_peers_may_speak_for_the_entrance(self):
        for host in ("10.0.0.0", "172.16.0.0", "192.168.0.0"):
            self.assertTrue(private_edge_peer((host, 443)))
        for host in ("127.0.0.1", "169.254.0.0", "172.32.0.1", "fd00::1"):
            self.assertFalse(private_edge_peer((host, 443)))

    def test_only_unspent_busy_turns_can_refund_a_quota(self):
        from unittest.mock import Mock, patch

        from depositarai.website_backend.app import _refund_busy_turn
        from depositarai.website_backend.boundary import WebsiteResponse

        for charged in (True, False):
            response = WebsiteResponse({"error": {"code": "busy"}}, status=429)
            self.assertFalse(response.charged)
            self.assertEqual(200, WebsiteResponse({}).status_code)
            response.charged = charged
            with patch(
                "depositarai.website_backend.app._refund_proof",
                return_value=PROOF,
            ) as prove:
                _refund_busy_turn(Mock(), response)
            self.assertEqual(prove.called, not charged)
            self.assertEqual(
                response.headers.get("x-depositar-turn-charged"),
                "1" if charged else None,
            )
            self.assertEqual(
                response.headers.get("x-depositar-quota-refund"),
                None if charged else PROOF,
            )

    def test_only_one_verified_guest_and_one_network_can_open_a_session(self):
        identity = EdgeIdentity()
        identity.secret = EDGE_KEY
        headers = [
            (name.lower().encode(), value.encode())
            for name, value in public_headers().items()
        ]
        access = identity.authenticate(headers)
        self.assertEqual((access.turns, access.window_seconds), (10, 86400))
        for turns, window in ((b"1", b"60"), (b"10000", b"604800")):
            limits = {
                b"x-depositar-turn-limit": turns,
                b"x-depositar-window-seconds": window,
            }
            access = identity.authenticate(
                [(k, limits.get(k, v)) for k, v in headers]
            )
            self.assertEqual(
                (access.turns, access.window_seconds),
                (int(turns), int(window)),
            )
        for name, value in (
            (b"x-depositar-edge-key", b"wrong"),
            (b"x-depositar-access-mode", b"private"),
            (b"x-depositar-turn-limit", b"0"),
            (b"x-depositar-turn-limit", b"10001"),
            (b"x-depositar-window-seconds", b"59"),
            (b"x-depositar-subject", b"\xff"),
        ):
            broken = [(k, value if k == name else v) for k, v in headers]
            with self.subTest(name=name), self.assertRaises(SessionError):
                identity.authenticate(broken)
        for pair in headers[1:]:
            with self.subTest(name=pair[0]), self.assertRaises(SessionError):
                identity.authenticate([*headers, pair])

    def test_only_one_valid_nonce_earns_a_refund_proof(self):
        identity = EdgeIdentity()
        identity.secret = EDGE_KEY
        name = b"x-depositar-quota-nonce"
        headers = [(name, NONCE.encode())]
        self.assertEqual(identity.refund_proof(headers), PROOF)
        for invalid in ([], headers * 2, [(name, b"invalid")]):
            self.assertIsNone(identity.refund_proof(invalid))

    def test_public_kinds_cannot_collide_or_become_private(self):
        self.assertEqual(Principal("private").owner, None)
        self.assertEqual(Principal("guest", ALICE).owner, "guest:" + ALICE)
        for kind, subject in (
            ("private", ALICE),
            ("guest", None),
            ("guest", "a" * 63),
            ("guest", "A" * 64),
            ("user", ALICE),
            ("operator", ALICE),
        ):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                Principal(kind, subject)

    def test_private_identity_never_proves_a_refund(self):
        headers = [(b"x-depositar-quota-nonce", NONCE.encode())]
        self.assertIsNone(EdgeIdentity().refund_proof(headers))

    def test_private_identity_ignores_untrusted_public_headers(self):
        headers = [
            (name.lower().encode(), value.encode())
            for name, value in public_headers().items()
        ]
        access = EdgeIdentity().authenticate(headers)
        self.assertEqual(access.principal, Principal("private"))
        self.assertEqual(access.mode, "private")
        self.assertEqual(
            access.payload(),
            {
                "mode": "private",
                "principal": {"kind": "private", "id": None},
                "access_verified": True,
                "limits": {"turns": None, "window_seconds": None},
            },
        )
