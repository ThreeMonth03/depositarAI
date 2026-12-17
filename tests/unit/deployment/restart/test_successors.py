"""The real runtime validators accept a restarted process only through an
epoch's successors table.

Each layer's validator is the one later commands use: ``start-release``
proves inference and the routed release beside it, and ``switch-gateway``
proves the routed release with its gateway and the standby release.
"""

from __future__ import annotations

import copy
import unittest

import pytest

from search.operations.deployment import process_identity
from search.operations.deployment.release import controller as release
from tests.unit.deployment.release import test_host as hosts

pytestmark = [pytest.mark.integration, pytest.mark.host_runtime]


def restart(rows, identifiers, offset=100):
    """New processes in the same containers, as after ``docker restart``."""
    for row in rows:
        if row["Id"] in identifiers:
            row["State"]["Pid"] += offset
            row["State"]["StartedAt"] = "2026-12-06T10:00:%02d.5Z" % (
                offset % 60
            )


def entry(snapshot, container_ids, sealed):
    """The successor a recovery records for one sealed proof."""
    rows = {row["Id"]: row for group in snapshot[0].values() for row in group}
    return {
        "container_ids": dict(container_ids),
        "observed_sha256": process_identity.observed_sha256(
            {role: rows[item] for role, item in container_ids.items()}
        ),
        "sealed_sha256": sealed,
    }


class RecoveredLayerTests(unittest.TestCase):
    def test_restarted_inference_needs_its_successor(self):
        host, _baseline, leased, _lease, verified = hosts.evidence(self)
        host.lease = host.make_lease(leased)
        host.observe(snapshot=leased)
        sealed = copy.deepcopy(verified[-1])
        restart(
            leased[0][host.inference_compose["name"]],
            set(sealed["container_ids"].values()),
        )
        with self.assertRaisesRegex(
            release.ReleaseError, "release_inference_receipt_changed"
        ):
            host.observe(snapshot=leased)
        successor = entry(
            leased, sealed["container_ids"], sealed["start_identity_sha256"]
        )
        with process_identity.successors([successor]):
            host.observe(snapshot=leased)
        self.assertEqual(sealed, verified[-1])

    def test_restarted_release_proves_its_completed_start(self):
        host, _baseline, leased, _lease, _verified = hosts.evidence(self)
        host.lease = host.make_lease(leased)
        host.observe(snapshot=leased)
        sealed = copy.deepcopy(host.last[1])
        restart(
            leased[0][host.compose["name"]],
            set(sealed["container_ids"].values()),
        )
        host.observe(snapshot=leased)
        self.assertNotEqual(sealed, host.last[1])
        successor = entry(
            leased, sealed["container_ids"], sealed["start_identity_sha256"]
        )
        with process_identity.successors([successor]):
            host.observe(snapshot=leased)
        self.assertEqual(sealed, host.last[1])

    def test_routed_peer_and_its_gateway_need_both_successors(self):
        host, _baseline, leased, lease, _verified = hosts.peer_evidence(self)
        host.lease = lease
        peer = host.peer
        restart(
            leased[0][peer.project],
            set(peer.routed_proof["container_ids"].values()),
        )
        with self.assertRaisesRegex(
            ValueError, "^release_peer_runtime_changed$"
        ):
            host.observe(snapshot=leased)
        successors = [
            entry(
                leased,
                proof["container_ids"],
                proof["start_identity_sha256"],
            )
            for proof in (peer.release_proof, peer.routed_proof)
        ]
        for partial in successors:
            with (
                self.subTest(roles=len(partial["container_ids"])),
                process_identity.successors([partial]),
                self.assertRaises(ValueError),
            ):
                host.observe(snapshot=leased)
        with process_identity.successors(successors):
            host.observe(snapshot=leased)

    def test_standby_peer_is_proved_until_it_restarts_again(self):
        host, _baseline, leased, lease, _verified = hosts.standby_evidence(
            self
        )
        host.lease = lease
        peer = host.peer
        ids = peer.release_proof["container_ids"]
        rows = leased[0][peer.project]
        restart(rows, set(ids.values()))
        with self.assertRaisesRegex(
            ValueError, "^release_peer_runtime_changed$"
        ):
            host.observe(snapshot=leased)
        successor = entry(
            leased, ids, peer.release_proof["start_identity_sha256"]
        )
        with process_identity.successors([successor]):
            host.observe(snapshot=leased)
        # Another restart is not the attested one.
        restart(rows, {ids["web"]}, offset=1)
        with (
            process_identity.successors([successor]),
            self.assertRaisesRegex(
                ValueError, "^release_peer_runtime_changed$"
            ),
        ):
            host.observe(snapshot=leased)


if __name__ == "__main__":
    unittest.main()
