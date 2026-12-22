"""The session Redis must hold every session slot in its container limit."""

import unittest

import pytest
import yaml

from search.operations.deployment import redis_session_assets
from search.operations.shared.paths import repository_root
from search.web import session_limits

pytestmark = pytest.mark.integration


class SessionStoreTests(unittest.TestCase):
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
        workloads = yaml.safe_load(
            (repository_root() / "deploy/k3s/chart/workloads.yaml").read_text()
        )
        memory = workloads[redis_session_assets.SERVICE]["memory"]
        limit = int(memory.removesuffix("Mi")) * 1024**2
        self.assertEqual(limit, session_limits.REDIS_CONTAINER_MEMORY)
        self.assertGreaterEqual(limit, maxmemory * 2)
