"""Private session infrastructure uses a single pinned, sealed CPU service."""

import tempfile
import unittest
from pathlib import Path

import pytest

from search.operations.config import DEFAULT_SESSION_PROJECT
from search.operations.deployment import redis_session_assets, session_store
from search.operations.image_recipes import REDIS_BASE
from search.web import session_limits
from tests.support.session_store_compose import render_sessions

pytestmark = pytest.mark.integration


class SessionStoreTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temporary) / session_store.DIRECTORY

    def render(self):
        return render_sessions(
            self.root, 1000, 1000, project=DEFAULT_SESSION_PROJECT
        )

    def test_redis_memory_reserves_all_session_slots_and_snapshots(self):
        config = dict(
            line.split(maxsplit=1)
            for line in redis_session_assets.CONFIG.splitlines()
        )
        maxmemory = int(config["maxmemory"])
        self.assertGreaterEqual(session_limits.SESSION_CAPACITY, 1000)
        state_bytes = (
            session_limits.SESSION_CAPACITY * session_limits.STATE_SLOT_BYTES
        )
        snapshot_bytes = (
            session_limits.SNAPSHOT_CAPACITY
            * session_limits.SNAPSHOT_SLOT_BYTES
        )
        self.assertGreaterEqual(
            maxmemory,
            state_bytes + snapshot_bytes + session_limits.REDIS_HEADROOM_BYTES,
        )
        self.assertEqual(config["maxmemory-policy"], "noeviction")
        profile = self.render()["services"][redis_session_assets.SERVICE]
        self.assertGreaterEqual(profile["mem_limit"], maxmemory * 2)

    def test_render_has_one_private_network_and_no_port_or_gpu(self):
        compose = self.render()
        service = compose["services"][redis_session_assets.SERVICE]
        self.assertEqual(service["image"], REDIS_BASE)
        self.assertIn("@sha256:", service["image"])
        self.assertEqual(service["networks"], ["private"])
        self.assertTrue(compose["networks"]["private"]["internal"])
        self.assertNotIn("ports", service)
        self.assertEqual(service["runtime"], "runc")
        self.assertEqual(
            service["environment"], {"NVIDIA_VISIBLE_DEVICES": "void"}
        )
        self.assertEqual(service["restart"], "unless-stopped")
