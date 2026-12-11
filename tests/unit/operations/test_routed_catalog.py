"""Which catalog slot switch-gateway and recover-runtime route.

A release on the staged candidate's slot keeps the candidate, as before.
The previous release of a metadata refresh routes its own slot's sealed
plan, and the receipt records that release's bundle. The switch, recovery
and restart steps are fakes: this proves the selection, not a deployment.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from search.operations import lifecycle
from search.operations.deployment.gateway import bindings, recovery, switch
from search.operations.deployment.release import peer
from search.operations.deployment.restart import controller as restart
from search.operations.lifecycle_errors import ProductLifecycleError
from search.operations.state import locked_state, operation_receipts
from tests.unit.deployment.release.test_peer import write
from tests.unit.deployment.test_composition import product


REVISION = "a" * 40
OLD, NEW = "1" * 12 + "-" + "a" * 12, "2" * 12 + "-" + "a" * 12
A = {"release_project": "depositar-ai-release-a", "revision": REVISION}
B = {"release_project": "depositar-ai-release-b", "revision": REVISION}


def plan(slot, manifest):
    return {
        "schema_version": 1,
        "project": "depositar-ai-catalog-" + slot,
        "revision": REVISION,
        "manifest_sha256": manifest,
    }


def lease(slot, bundle):
    return {
        "catalog_project": "depositar-ai-catalog-" + slot,
        "bundle_id": bundle * 64,
        "manifest_sha256": bundle * 63 + "f",
    }


class RoutedCatalogTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="depositar-routed-")
        self.addCleanup(temporary.cleanup)
        self.config = replace(
            product(), state_root=Path(temporary.name) / "state"
        )
        self.leases = {
            A["release_project"]: lease(OLD, "1"),
            B["release_project"]: lease(NEW, "2"),
        }
        self.plans = {
            OLD: plan(OLD, "1" * 63 + "f"),
            NEW: plan(NEW, "2" * 63 + "f"),
        }
        self.candidate = {
            "bundle_id": "2" * 64,
            "manifest_sha256": "c" * 64,
            "source_revision": REVISION,
        }
        with locked_state(self.config, create=True) as store:
            for slot, value in self.plans.items():
                write(store.fd, f"catalogs/{slot}/plan.json", value)
            store.write("index-candidate.json", self.plans[NEW])
        for target, name, value in (
            (lifecycle, "revision", mock.Mock(return_value=REVISION)),
            (lifecycle, "_require_revision", mock.Mock()),
            (lifecycle, "_candidate", lambda store: dict(self.candidate)),
            (lifecycle, "_index_plan", self.index_plan),
            (peer, "release_lease", self.release_lease),
        ):
            mock.patch.object(target, name, value).start()
        self.addCleanup(mock.patch.stopall)

    def index_plan(self, store, candidate, source_revision, **options):
        return {"fixture": "staged candidate"}

    def release_lease(self, store, release):
        return dict(self.leases[release["release_project"]])

    def routed(self, target, *, switch_target=False):
        with locked_state(self.config) as store:
            return lifecycle._routed_catalog(
                store,
                target,
                REVISION,
                {},
                repo_root=Path("/srv/checkout"),
                runner=None,
                switch_target=switch_target,
            )

    def test_previous_release_routes_its_own_sealed_slot(self):
        routed, metadata, compatibility = self.routed(A)
        self.assertEqual(routed, self.plans[OLD])
        self.assertEqual(
            metadata,
            {
                key: self.leases[A["release_project"]][key]
                for key in ("bundle_id", "manifest_sha256")
            },
        )
        self.assertIsNone(compatibility)

    def test_release_on_the_staged_slot_keeps_the_candidate(self):
        routed, metadata, _compatibility = self.routed(B)
        self.assertEqual(routed, {"fixture": "staged candidate"})
        self.assertEqual(metadata, lifecycle._outcome(self.candidate))

    def test_without_a_target_or_staged_plan_the_candidate_applies(self):
        expected = lifecycle._outcome(self.candidate)
        self.assertEqual(self.routed(None)[1], expected)
        with locked_state(self.config) as store:
            lifecycle.os.unlink("index-candidate.json", dir_fd=store.fd)
        self.assertEqual(self.routed(A)[1], expected)

    def test_a_slot_plan_that_does_not_match_the_lease_is_refused(self):
        for kind in ("manifest", "missing", "name"):
            with self.subTest(kind=kind):
                record = self.leases[A["release_project"]]
                original = dict(record)
                if kind == "manifest":
                    record["manifest_sha256"] = "0" * 64
                elif kind == "missing":
                    record["catalog_project"] = (
                        "depositar-ai-catalog-" + "3" * 12 + "-" + "a" * 12
                    )
                else:
                    record["catalog_project"] = "depositar-ai-catalog-x"
                with self.assertRaisesRegex(
                    ProductLifecycleError, "^product_release_catalog_invalid$"
                ):
                    self.routed(A)
                record.update(original)

    def test_a_slot_of_another_recipe_needs_a_compatible_checkout(self):
        self.plans[OLD]["revision"] = "b" * 40
        with locked_state(self.config) as store:
            write(store.fd, f"catalogs/{OLD}/plan.json", self.plans[OLD])
        from search.operations.catalog import backend

        with mock.patch.object(
            backend, "validate_compatibility", return_value={"same": True}
        ):
            self.assertEqual(self.routed(A)[2], {"same": True})
        with mock.patch.object(
            backend, "validate_compatibility", side_effect=ValueError
        ):
            with self.assertRaisesRegex(
                ProductLifecycleError, "^product_release_catalog_invalid$"
            ):
                self.routed(A, switch_target=True)
        with mock.patch.object(
            backend,
            "validate_compatibility",
            side_effect=backend.IncompatibleCatalog,
        ):
            self.assertEqual(
                self.routed(A, switch_target=True)[0], self.plans[OLD]
            )
            with self.assertRaises(ProductLifecycleError):
                self.routed(A)

    # The commands ----------------------------------------------------------

    def switched(self, **options):
        calls = []

        def fake(config, store, source_revision, catalog_plan, **_options):
            calls.append(catalog_plan)
            return {
                "status": "gateway_active",
                "active_changed": True,
                "activation_performed": True,
                "confers_runtime_authority": True,
            }

        return calls, fake

    def receipt(self):
        with locked_state(self.config) as store:
            (value,) = operation_receipts(store)
        return value

    def test_switching_back_routes_the_standby_release_slot(self):
        calls, fake = self.switched()
        with (
            mock.patch.object(switch, "switch_gateway", fake),
            mock.patch.object(bindings, "standby_release", return_value=A),
        ):
            lifecycle.switch_gateway(self.config, repo_root=Path("/srv/x"))
        self.assertEqual(calls, [self.plans[OLD]])
        self.assertEqual(
            self.receipt()["bundle_id"],
            self.leases[A["release_project"]]["bundle_id"],
        )

    def test_switch_recovery_routes_the_journal_target(self):
        for action, target in (("abort", A), ("resume", B)):
            with self.subTest(action=action):
                calls, fake = self.switched()
                with (
                    mock.patch.object(recovery, "recover_switch", fake),
                    mock.patch.object(
                        recovery, "close_interrupted", return_value=None
                    ),
                    mock.patch.object(
                        recovery, "target_release", return_value=target
                    ) as named,
                ):
                    lifecycle.switch_gateway(
                        self.config, recover=action, repo_root=Path("/srv/x")
                    )
                self.assertEqual(named.call_args.args[1], action)
                expected = (
                    self.plans[OLD]
                    if target is A
                    else {"fixture": "staged candidate"}
                )
                self.assertEqual(calls, [expected])

    def test_recover_runtime_routes_the_routed_release_slot(self):
        plans = []
        with locked_state(self.config) as store:
            store.write("active.json", A)

        @contextmanager
        def session(config, store, revision, catalog_plan, **options):
            plans.append(catalog_plan)
            yield mock.Mock(recover=mock.Mock(return_value={"status": "ok"}))

        with (
            mock.patch.object(restart, "close_interrupted", return_value=None),
            mock.patch.object(restart, "session", session),
            mock.patch.object(peer, "read_pointer", return_value=A),
        ):
            lifecycle.recover_runtime(self.config, repo_root=Path("/srv/x"))
        self.assertEqual(plans, [self.plans[OLD]])
        self.assertEqual(
            self.receipt()["manifest_sha256"],
            self.leases[A["release_project"]]["manifest_sha256"],
        )


if __name__ == "__main__":
    unittest.main()
