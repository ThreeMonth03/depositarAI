"""Check owner isolation, expiry and capacity of in-memory searches."""

import asyncio
import unittest
from unittest import mock

from depositarai.website_backend.sessions import SessionError, Sessions
from tests.support.web_support import ALICE, BOB
from tests.trace.fixtures import NOTICE_VERSION


class OwnerSessionTests(unittest.TestCase):
    def test_another_owner_cannot_clear_or_read_the_search(self):
        store = Sessions()
        token = store.create(ALICE)
        withdraw = mock.Mock()
        self.assertIsNone(asyncio.run(store.clear(token, BOB, withdraw)))
        withdraw.assert_not_called()
        self.assertIn(token, store.items)

    def test_a_reply_disappears_at_expiry_while_the_session_lives(self):
        store = Sessions(clock=lambda: 10)
        token = store.create(ALICE)
        session = store.get(token, ALICE)
        session.saved_reply = mock.Mock()
        session.reply_expires = 10
        store.reap()
        self.assertIsNone(session.saved_reply)
        self.assertIs(session, store.get(token, ALICE))

    def test_consent_belongs_only_to_the_recorded_search(self):
        store = Sessions()
        for capture in (True, False):
            token = store.create(
                ALICE,
                capture=capture,
                consented_at="today",
                consent_version=NOTICE_VERSION,
            )
            session = store.get(token, ALICE)
            self.assertEqual(session.capture_enabled, capture)
            self.assertEqual(bool(session.shared_search_id), capture)
            self.assertEqual(
                session.consented_at, "today" if capture else None
            )
            self.assertEqual(
                session.consent_version, NOTICE_VERSION if capture else None
            )
            self.assertEqual(
                session.capture_status, "ready" if capture else "disabled"
            )

    def test_a_pending_deletion_keeps_its_session(self):
        for status in ("pending", "unavailable"):
            store = Sessions(owner_capacity=1)
            token = store.create(ALICE)
            store.get(token, ALICE).deletion_status = status
            with self.assertRaises(SessionError):
                store.create(ALICE)
            self.assertIn(token, store.items)

    def test_other_owner_cannot_read_begin_or_delete(self):
        store = Sessions()
        token = store.create(ALICE)
        for owner in (BOB, None):
            for operation in (
                lambda: store.get(token, owner),
                lambda: store.begin(token, 0, owner),
                lambda: store.get("missing", owner),
            ):
                with self.assertRaises(SessionError) as caught:
                    operation()
                self.assertEqual(
                    (caught.exception.status, caught.exception.code),
                    (410, "session_expired"),
                )
            store.delete(token, owner)
            self.assertIn(token, store.items)
        self.assertFalse(store.get(token, ALICE).busy)
        store.delete(token, ALICE)
        self.assertNotIn(token, store.items)

    def test_a_new_session_ends_the_oldest_idle_one_of_its_owner(self):
        store = Sessions(clock=iter(range(100)).__next__)
        other = store.create(BOB)
        first, second = store.create(ALICE), store.create(ALICE)
        third = store.create(ALICE)
        self.assertEqual({other, second, third}, store.items.keys())
        with self.assertRaises(SessionError) as caught:
            store.get(first, ALICE)
        self.assertEqual(
            (410, "session_expired"),
            (caught.exception.status, caught.exception.code),
        )

    def test_a_new_session_never_ends_a_running_search(self):
        store = Sessions()
        first = store.create(ALICE)
        store.begin(first, 0, ALICE)
        second = store.create(ALICE)
        third = store.create(ALICE)
        self.assertEqual({first, third}, store.items.keys())
        store.begin(third, 0, ALICE)
        with self.assertRaises(SessionError) as caught:
            store.create(ALICE)
        self.assertEqual(
            (429, "session_busy"),
            (caught.exception.status, caught.exception.code),
        )
        self.assertEqual({first, third}, store.items.keys())
        self.assertNotIn(second, store.items)
        other = store.create(BOB)
        self.assertEqual({first, third, other}, store.items.keys())
        self.assertEqual(BOB, store.get(other, BOB).owner)
        self.assertTrue(store.get(first, ALICE).busy)
        self.assertTrue(store.get(third, ALICE).busy)

    def test_a_new_session_never_ends_a_recorded_search(self):
        store = Sessions(clock=iter(range(100)).__next__)
        recorded = store.create(ALICE, capture=True)
        store.create(ALICE)
        # The recorded search is the oldest, but the other one gives way.
        second = store.create(ALICE, capture=True)
        self.assertEqual({recorded, second}, store.items.keys())
        with self.assertRaises(SessionError) as caught:
            store.create(ALICE)
        self.assertEqual("session_capacity", caught.exception.code)
        self.assertEqual({recorded, second}, store.items.keys())

    def test_a_refused_session_leaves_the_earlier_ones(self):
        here, elsewhere = "203.0.113.0/24", "198.51.100.0/24"
        store = Sessions(network_capacity=2, clock=iter(range(100)).__next__)
        first, second = [store.create(ALICE, network=here) for _ in range(2)]
        others = {
            store.create(owner, network=elsewhere)
            for owner in (BOB, "guest:" + "c" * 64)
        }
        with self.assertRaises(SessionError) as caught:
            store.create(ALICE, network=elsewhere)
        self.assertEqual("session_capacity", caught.exception.code)
        self.assertEqual({first, second} | others, store.items.keys())
        # In a full network, the ended session makes the room for the new one.
        replacement = store.create(ALICE, network=here)
        self.assertEqual({second, replacement} | others, store.items.keys())
        self.assertEqual(ALICE, store.get(replacement, ALICE).owner)

    def test_expiry_releases_capacity_and_keeps_absolute_ttl(self):
        now = [0]
        store = Sessions(capacity=1, ttl=10, clock=lambda: now[0])
        first = store.create(ALICE)
        now[0] = 9
        store.get(first, ALICE)
        with self.assertRaises(SessionError):
            store.create(ALICE)
        now[0] = 10
        self.assertNotEqual(store.create(ALICE), first)

    def test_a_class_behind_one_address_fits(self):
        store = Sessions()
        for visitor in range(50):
            store.create(f"guest:{visitor:064x}", network="203.0.113.0/24")
        with self.assertRaises(SessionError) as caught:
            store.create("guest:" + "f" * 64, network="203.0.113.0/24")
        self.assertEqual("session_capacity", caught.exception.code)

    def test_a_capped_network_holds_only_its_share_of_sessions(self):
        store = Sessions(network_capacity=2)
        for subject in (ALICE, BOB):
            store.create("guest:" + subject, network="203.0.113.0/24")
        with self.assertRaises(SessionError) as caught:
            store.create("guest:" + "c" * 64, network="203.0.113.0/24")
        self.assertEqual(caught.exception.code, "session_capacity")
        # Another network, or a session without a capped network, still fits.
        owner = "guest:" + "c" * 64
        other = store.create(owner, network="198.51.100.0/24")
        self.assertIsNotNone(store.get(other, owner).network)
        uncapped = "guest:" + "e" * 64
        token = store.create(uncapped)
        self.assertIsNone(store.get(token, uncapped).network)
        self.assertEqual(4, len(store.items))
        # The store keeps only an opaque key of the network.
        self.assertNotIn(
            "203.0.113.0/24",
            {session.network for session in store.items.values()},
        )

    def test_private_capacity_remains_unchanged(self):
        store = Sessions(capacity=3)
        for _ in range(3):
            store.create()
        with self.assertRaises(SessionError):
            store.create()

    def test_inflight_owner_capacity_survives_expiry_and_delete_attempt(self):
        now = [0]
        store = Sessions(owner_capacity=1, ttl=10, clock=lambda: now[0])
        token = store.create(ALICE)
        session = store.begin(token, 0, ALICE)
        with self.assertRaises(SessionError) as caught:
            store.delete(token, ALICE)
        self.assertEqual(caught.exception.code, "session_busy")
        store.delete(token, BOB)
        now[0] = 10
        with self.assertRaises(SessionError) as caught:
            store.get(token, ALICE)
        self.assertEqual(caught.exception.code, "session_expired")
        with self.assertRaises(SessionError) as caught:
            store.create(ALICE)
        self.assertEqual(caught.exception.code, "session_busy")
        session.busy = False
        self.assertNotEqual(store.create(ALICE), token)
