"""Check that speed refusals leave quotas free."""

from __future__ import annotations

import json

import pytest

from .fixtures import BurstFixture

pytestmark = pytest.mark.docker(job="entry-policy-runtime")


class PublicEntrySpeedTests(BurstFixture):
    counter_observer = True
    burst_fixture = True
    quota_per_guest = 3
    quota_per_network = 4

    @classmethod
    def configure_storage_fixture(cls, root):
        super().configure_storage_fixture(root)
        path = root / "public-entry/apisix.yaml"
        routes = json.loads(path.read_text().removesuffix("#END\n"))
        (turn,) = [r for r in routes["routes"] if r["id"] == "turn"]
        turn["plugins"]["limit-req"].update(rate=1, burst=0)
        path.write_text(json.dumps(routes) + "\n#END\n")

    def test_speed_refusal_leaves_all_quotas_free(self):
        guests = ["slow", "fast"]
        for guest in guests:
            self.open_guest_session(guest)
        results = self.burst("turn", guests)
        self.assertCountEqual(
            [(r["status"], r["code"]) for r in results],
            [(200, None), (429, "rate_limited")],
        )
        self.assertEqual(self.calls(), 1)
        self.wait_for_turn_counts(
            individual=[1], network=[1], global_counts=[1]
        )
