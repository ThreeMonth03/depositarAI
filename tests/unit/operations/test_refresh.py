"""Scheduled catalog refresh with a real sync and receipts; no Docker/GPU.

Every step after sync is a fake that writes the receipt its real command
would and records its call. A fake switch-gateway or activate-gateway
writes the new pointer and a fake stop-gateway removes it, so a test can
see whether the routed release changed. These fakes prove orchestration
only: order, locking, stopping and the summary, not a deployed refresh.
"""

from __future__ import annotations

from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
from ssl import SSLCertVerificationError
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from search.catalog.build import builder
from search.catalog.bundle import CatalogBundle
from search.catalog.resources import resource_url
from search.operations import cli, lifecycle, local_status, refresh
from search.operations.config import ProductConfig
from search.operations.deployment import catalog_retire, teardown
from search.operations.deployment.gateway import bindings
from search.operations.deployment.release.controller import ReleaseError
from search.operations.lifecycle_errors import ProductLifecycleError
from search.operations.metadata import retention, source, sync, visibility
from search.operations.shared import private_io
from search.operations.state import (
    CATALOG_RETIREMENT,
    MAX_OPERATIONS,
    StateStore,
    locked_state,
    operation,
    operation_receipts,
    sync_failure_name,
)
from tests.unit.deployment import test_catalog_stop
from tests.unit.deployment.test_composition import product
from tests.unit.operations.metadata.fixtures import keyset_page


REVISION = "a" * 40
LEGACY_REVISION = "dbddaa685cef16c749167450af2461f281ccbf5c"
LEGACY_REFRESH_REVISION = "395641e3eade0b748d769f36d3636e6ee9a33dca"
IDS = [f"00000000-0000-4000-8000-00000000000{index}" for index in (1, 2, 3)]
# The same inference slot: B starts beside A and the gateway switches.
STEPS = (
    "stage-catalog",
    "prepare-query",
    "build-images",
    "start-release",
    "prepare-gateway",
    "switch-gateway",
    "stop-release",
    "stop-catalog",
)
# A new inference slot: the outage order.
OUTAGE_STEPS = (
    "stage-catalog",
    "prepare-query",
    "build-images",
    "cutover-preflight",
    "stop-gateway",
    "stop-release",
    "stop-inference",
    "start-inference",
    "start-release",
    "prepare-gateway",
    "activate-gateway",
    "stop-catalog",
)
INFERENCE = "inference-" + "1" * 12
# The receipt each fake writes, as its real command would.
RECEIPTS = {name: name for name in OUTAGE_STEPS + STEPS} | {
    "stage-catalog": "build-vectors"
}
STATUSES = {
    "stage-catalog": "vectors-complete",
    "prepare-query": "query-ready",
    "build-images": "images_staged",
    "switch-gateway": "gateway_active",
    "stop-gateway": "gateway_stopped",
    "stop-release": "release_stopped",
    "stop-inference": "inference_stopped",
    "start-inference": "runtime_running",
    "start-release": "private_release_running",
    "prepare-gateway": "gateway_prepared",
    "activate-gateway": "gateway_active",
    "stop-catalog": "catalog_stopped",
}


def dataset(index, title="Public metadata"):
    return {
        "id": IDS[index],
        "name": f"dataset-{index}",
        "title": f"{title} {index}",
        "private": False,
        "state": "active",
        "type": "dataset",
        "resources": [],
    }


def fetcher(rows):
    def fetch(after_id, size, _deadline):
        return keyset_page(rows, after_id, size)

    return fetch


def profiled_dataset(index):
    row = {
        **dataset(0),
        "id": f"00000000-0000-4000-8000-{index:012d}",
        "name": f"profiled-{index}",
    }
    identifier = f"11111111-1111-4111-8111-{index:012d}"
    row["resources"] = [
        {
            "id": identifier,
            "name": "Samples",
            "format": "CSV",
            "url": "https://data.depositar.io/samples.csv",
            "size": 40,
            "last_modified": "2026-01-01T00:00:00",
        }
    ]
    entry = {
        "context": {
            "resource_id": identifier,
            "name": "Samples",
            "format": "CSV",
            "url": resource_url(
                f"https://data.depositar.io/dataset/{row['name']}", identifier
            ),
            "columns": ["sample_value"],
            "excerpt": "",
        },
        "index_text": "sample_value",
        "profile_sha256": "1" * 64,
        "source_manifest_sha256": "2" * 64,
        "content_sha256": "3" * 64,
        "extractor_image_id": "sha256:" + "4" * 64,
        "extractor_source_sha256": "5" * 64,
        "acquired_at": 100,
        "truncated": False,
    }
    return row, [entry]


class StepFailure(ValueError):
    """A step's failure; the CLI would report it without a fixed code."""


class RefreshTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="depositar-refresh-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(
            patch.object(lifecycle, "revision", return_value=REVISION)
        )
        self.patches.enter_context(
            patch.object(
                local_status, "_activation_evidence", side_effect=self.active
            )
        )
        self.patches.enter_context(
            patch.object(
                local_status,
                "_standby_evidence",
                side_effect=lambda *_: self.standby,
            )
        )
        for name, fake in (
            ("_stage_synced_locked", self.stage),
            ("_prepare_query_locked", self.fake("prepare-query")),
            ("_build_images_locked", self.fake("build-images")),
            ("_preflight_update_locked", self.cutover_preflight),
            ("_stop_locked", self.stop),
            ("_start_inference_locked", self.fake("start-inference")),
            ("_start_release_locked", self.fake("start-release")),
            ("_prepare_gateway_locked", self.fake("prepare-gateway")),
            ("_activate_gateway_locked", self.activate),
            ("_switch_gateway_locked", self.switch),
            ("_stop_catalog_locked", self.stop_catalog),
        ):
            self.patches.enter_context(
                patch.object(lifecycle, name, side_effect=fake)
            )
        self.cases = 0
        self.new_case()

    def new_case(self, rows=None, contexts=None):
        """A fresh state root that routes a sealed catalog."""
        self.cases += 1
        self.config = ProductConfig(
            2,
            self.root / f"product-{self.cases}",
            self.root / "api-models",
            self.root / "embedding-models",
            self.root / "reranker-models",
            product().gpus,
        )
        self.events = []
        self.failing = None
        self.standby = None
        self.vector_status = "vectors-complete"
        self.inference_changed = False
        self.to_stop = None
        self.now = 1796515200
        self.rows = (
            [dataset(index) for index in range(3)] if rows is None else rows
        )
        initial = lifecycle.sync_metadata(
            self.config, fetch=fetcher(self.rows)
        )
        with locked_state(self.config) as store:
            if contexts:
                built = builder.build_bundle(
                    Path(initial["snapshot_path"]),
                    store.root / "cache/bundles",
                    resource_context=contexts,
                )
                lifecycle._publish_candidate(
                    store, REVISION, {**initial, **built}
                )
            candidate = store.read("candidate.json")
            self.release_slot = (
                f"release-{candidate['bundle_id'][:12]}-{REVISION[:12]}"
            )
            self.catalog_slot = (
                f"{candidate['bundle_id'][:12]}-{REVISION[:12]}"
            )
            self.pointer = self.routed(candidate)
            store.write("active.json", self.pointer)
            store.write(
                "index-candidate.json",
                {
                    "schema_version": 1,
                    "revision": REVISION,
                    "project": "depositar-ai-catalog-" + self.catalog_slot,
                    **{
                        key: candidate[key]
                        for key in (
                            "bundle_path",
                            "manifest_sha256",
                            "document_count",
                        )
                    },
                },
            )
            for parent, name in (
                ("releases", self.release_slot),
                ("catalogs", self.catalog_slot),
            ):
                os.makedirs(self.config.state_root / parent / name, 0o700)
                os.chmod(self.config.state_root / parent, 0o700)
            self.write_test_record(
                store.root / "releases" / self.release_slot / "lease.json",
                {
                    "release_project": self.pointer["release_project"],
                    **lifecycle._outcome(candidate),
                },
            )

    @staticmethod
    def routed(candidate, revision=REVISION):
        return {
            "schema_version": 1,
            "status": "gateway_active",
            "revision": revision,
            "project": "depositar-ai-gateway",
            "release_project": "depositar-ai-release-"
            + candidate["bundle_id"][:12]
            + "-"
            + revision[:12],
            "bundle_id": candidate["bundle_id"],
            "manifest_sha256": candidate["manifest_sha256"],
            "activation_complete_sha256": "e" * 64,
            "active_changed": True,
        }

    def active(self, store, _operations, _names, _reasons):
        """Stand in for verified activation records with ``active.json``."""
        try:
            return store.read("active.json")
        except FileNotFoundError:
            return None

    def assert_locked(self, store):
        self.assertIsInstance(store, StateStore)
        with self.assertRaisesRegex(ValueError, "product_operation_busy"):
            with locked_state(self.config):
                pass

    def step(self, store, name, outcome_update=None):
        """Record one fake step under its real receipt; fail on request."""
        self.assert_locked(store)
        self.events.append(name)
        with operation(store, RECEIPTS[name], REVISION) as outcome:
            if self.failing == name:
                raise StepFailure("private detail")
            outcome.update(outcome_update or {})
        return {"status": STATUSES[name], "active_changed": False}

    def fake(self, name):
        def run(_config, store, _revision, **_options):
            report = self.step(store, name)
            if name == "build-images":
                report["inference_slot"] = {
                    "new_slot_required": self.inference_changed,
                    "to_stop": self.to_stop,
                }
            return report

        return run

    def stage(self, _config, store, _revision, **_options):
        # The refresh published the changed candidate before staging it.
        self.assertNotEqual(
            self.pointer["bundle_id"],
            store.read("candidate.json")["bundle_id"],
        )
        report = self.step(store, "stage-catalog")
        return {**report, "status": self.vector_status}

    def cutover_preflight(
        self, _config, store, _target, _stack, runtime, **_options
    ):
        self.assert_locked(store)
        self.preflight_deadline = runtime.deadline
        self.events.append("cutover-preflight")
        if self.failing == "cutover-preflight":
            raise StepFailure("private detail")
        return {"status": "passed"}, lambda **_: None

    def stop(self, _config, store, _revision, name, _action, _root, **options):
        if name == "stop-release":
            self.assertEqual(self.release_slot, options["slot"])
            # Only the switch path leaves A standing by.
            self.assertEqual(
                self.to_stop is None, options.get("end_rollback", False)
            )
            return self.step(store, name)
        if name == "stop-inference":
            self.assertEqual(self.to_stop, options["slot"])
            return self.step(store, name)
        self.assertTrue(options["for_update"])
        report = self.step(store, name, {"active_changed": True})
        os.unlink("active.json", dir_fd=store.fd)
        return {**report, "active_changed": True}

    def activate(self, _config, store, _revision, **_options):
        report = self.step(store, "activate-gateway", {"active_changed": True})
        store.write("active.json", self.routed(store.read("candidate.json")))
        return {**report, "active_changed": True}

    def switch(self, _config, store, _revision, **options):
        self.assertIn("http_probe", options)
        report = self.step(store, "switch-gateway", {"active_changed": True})
        store.write(
            "active.json",
            self.routed(store.read("candidate.json")),
            replace=True,
        )
        return {
            **report,
            "active_changed": True,
            "phase_timings": {"gateway_outage": {"count": 1, "ms": 1500}},
        }

    def stop_catalog(self, _config, store, _revision, *, slot, **_options):
        self.assertEqual(self.catalog_slot, slot)
        return self.step(store, "stop-catalog")

    def refresh(self, rows=None, **options):
        return lifecycle.refresh_catalog(
            self.config,
            fetch=fetcher(self.rows if rows is None else rows),
            clock=lambda: self.now,
            **options,
        )

    def record(self, name):
        with locked_state(self.config) as store:
            try:
                return store.read(name)
            except FileNotFoundError:
                return None

    def receipts(self):
        with locked_state(self.config) as store:
            return operation_receipts(store)

    def changed_rows(self, count=1):
        return [
            dataset(index, "Revised" if index < count else "Public metadata")
            for index in range(3)
        ]

    def test_unchanged_metadata_runs_only_the_sync(self):
        candidate = self.record("candidate.json")
        report = self.refresh()
        self.assertEqual("unchanged", report["status"])
        self.assertEqual([], self.events)
        self.assertEqual(
            ["preflight", "sync"], [item["step"] for item in report["steps"]]
        )
        self.assertEqual(
            {"added": 0, "missing": 0, "changed": 0}, report["diff"]
        )
        self.assertEqual(candidate, self.record("candidate.json"))
        self.assertEqual(self.pointer, self.record("active.json"))
        # Both syncs are on record; only the first named a candidate.
        self.assertEqual(
            [True, False],
            sorted(
                ("bundle_id" in item for item in self.receipts()),
                reverse=True,
            ),
        )
        self.assertEqual(report, self.record(refresh.SUMMARY))

    def test_equivalent_polygon_rotation_does_not_trip_change_limit(self):
        ring = [
            [121.5, 25.05],
            [121.501, 25.05],
            [121.501, 25.051],
            [121.5, 25.05],
        ]
        rotated = ring[1:-1] + ring[:2]
        rows = [
            {
                **dataset(0),
                "id": f"00000000-0000-4000-8000-{number:012d}",
                "name": f"area-fixture-{number}",
                "spatial": {"type": "Polygon", "coordinates": [ring]},
            }
            for number in range(201)
        ]
        self.new_case(rows)
        report = self.refresh(
            [
                {
                    **row,
                    "spatial": {"type": "Polygon", "coordinates": [rotated]},
                }
                for row in rows
            ]
        )
        self.assertEqual(
            ("unchanged", 0), (report["status"], report["diff"]["changed"])
        )

    def test_refresh_publishes_a_move_with_no_search_text_change(self):
        rows = [dataset(i) for i in range(3)]
        rows[0]["spatial"] = {"type": "Point", "coordinates": [121, 25]}
        self.new_case(rows)
        initial = self.record("candidate.json")
        moved = {"coordinates": [139.7, 35.6], "type": "Point"}
        report = self.refresh([{**rows[0], "spatial": moved}, *rows[1:]])
        self.assertEqual("refreshed", report["status"])
        self.assertEqual(
            {"added": 0, "missing": 0, "changed": 1}, report["diff"]
        )
        self.assertNotEqual(
            initial["bundle_id"], self.record("candidate.json")["bundle_id"]
        )
        self.assertNotEqual(self.pointer, self.record("active.json"))

    def test_unchanged_profiled_catalog_runs_only_sync(self):
        row, entries = profiled_dataset(1)
        self.new_case([row], {row["id"]: entries})
        candidate = self.record("candidate.json")
        report = self.refresh()
        self.assertEqual("unchanged", report["status"])
        self.assertEqual(0, report["diff"]["changed"])
        self.assertEqual([], self.events)
        self.assertEqual(candidate, self.record("candidate.json"))

    def test_refresh_reconciles_kept_and_discarded_profile_resources(self):
        profiled = [profiled_dataset(index) for index in range(1, 5)]
        kept, removed, changed, incomplete = rows = [
            row for row, _ in profiled
        ]
        incomplete["resources"][0]["last_modified"] = "unknown"
        self.new_case(rows, {row["id"]: entries for row, entries in profiled})

        removed["resources"].clear()
        changed["resources"][0]["size"] += 1
        report = self.refresh()
        self.assertEqual("refreshed", report["status"])
        result_path = (
            self.config.state_root
            / "cache/runs"
            / report["sync_run"]
            / "result.json"
        )
        sync = json.loads(result_path.read_text(encoding="utf-8"))
        counts = sync["resource_profiles"]
        self.assertEqual(1, counts["carried_count"])
        self.assertEqual(2, counts["missing_count"])
        self.assertEqual(3, counts["discarded_count"])

        bundle = CatalogBundle.load(
            Path(sync["bundle_path"]),
            expected_manifest_sha256=sync["manifest_sha256"],
        )
        self.assertEqual(
            3, sum(row["resource_count"] for row in bundle.documents)
        )
        self.assertEqual(
            {(kept["id"], kept["resources"][0]["id"])},
            {
                (row["dataset_id"], context["resource_id"])
                for row in bundle.documents
                for context in row["resource_context"]
            },
        )

    def test_real_profile_losses_count_toward_the_default_limit(self):
        profiled = [profiled_dataset(index) for index in range(201)]
        rows = [row for row, _ in profiled]
        contexts = {row["id"]: entries for row, entries in profiled}
        self.new_case(rows, contexts)
        candidate = self.record("candidate.json")
        for row in rows:
            row["resources"][0]["size"] += 1
        paused = self.refresh()
        self.assertEqual("paused", paused["status"])
        self.assertEqual("refresh_changed_limit", paused["reason"])
        self.assertEqual(201, paused["diff"]["changed"])
        self.assertEqual([], self.events)
        self.assertEqual(candidate, self.record("candidate.json"))
        self.assertEqual(self.pointer, self.record("active.json"))

        rows[-1]["resources"][0]["size"] -= 1
        accepted = self.refresh()
        self.assertEqual("refreshed", accepted["status"])
        self.assertEqual(200, accepted["diff"]["changed"])

    def test_a_change_switches_beside_the_routed_release(self):
        report = self.refresh(self.changed_rows())
        self.assertEqual("refreshed", report["status"])
        self.assertEqual("switch", report["path"])
        self.assertEqual(list(STEPS), self.events)
        self.assertEqual(
            ["preflight", "sync", *STEPS],
            [item["step"] for item in report["steps"]],
        )
        # The outage is the gateway exchange the switch measured.
        self.assertEqual(1.5, report["outage_seconds"])
        self.assertEqual(
            {"added": 0, "missing": 0, "changed": 1}, report["diff"]
        )
        self.assertEqual(
            {"release": self.release_slot, "catalog": self.catalog_slot},
            report["replaced"],
        )
        candidate = self.record("candidate.json")
        self.assertEqual(candidate["bundle_id"], report["bundle_id"])
        self.assertEqual(
            candidate["bundle_id"], self.record("active.json")["bundle_id"]
        )
        self.assertNotEqual(self.pointer["bundle_id"], report["bundle_id"])
        self.assertEqual("2026-12-06T00:00:00Z", report["outage_started_at"])
        self.assertNotIn("site_offline", report)
        self.assertEqual(report, self.record(refresh.SUMMARY))

    def test_a_new_inference_slot_pauses_without_touching_the_route(self):
        for to_stop, allow_outage in (
            (INFERENCE, False),
            (None, False),
            (None, True),
        ):
            with self.subTest(to_stop=to_stop, allow_outage=allow_outage):
                self.new_case()
                self.inference_changed = True
                self.to_stop = to_stop
                report = self.refresh(
                    self.changed_rows(), allow_inference_outage=allow_outage
                )
                self.assertEqual(
                    ("paused", "refresh_inference_slot_changed"),
                    (report["status"], report["reason"]),
                )
                self.assertEqual(list(STEPS[:3]), self.events)
                self.assertEqual(self.pointer, self.record("active.json"))

    def test_manual_opt_in_takes_the_inference_outage_order(self):
        self.inference_changed = True
        self.to_stop = INFERENCE
        report = self.refresh(self.changed_rows(), allow_inference_outage=True)
        self.assertEqual(
            ("refreshed", "outage"), (report["status"], report["path"])
        )
        self.assertEqual(list(OUTAGE_STEPS), self.events)
        self.assertGreaterEqual(report["outage_seconds"], 0)
        self.assertNotEqual(
            self.pointer["bundle_id"], self.record("active.json")["bundle_id"]
        )

    def test_late_image_build_pauses_before_starting_cutover(self):
        for inference in (None, INFERENCE):
            with self.subTest(inference=inference):
                self.new_case()
                self.inference_changed = inference is not None
                self.to_stop = inference
                # The whole run had three hours. Only one remains after
                # preparing the candidate and its images.
                now = time.monotonic_ns()
                with patch.object(
                    refresh,
                    "monotonic_ns",
                    side_effect=[now, now + 7_200 * 10**9],
                ):
                    report = self.refresh(
                        self.changed_rows(),
                        allow_inference_outage=self.inference_changed,
                        deadline_seconds=10_800,
                    )
                self.assertEqual(
                    ("paused", "refresh_cutover_deadline"),
                    (report["status"], report.get("reason")),
                )
                self.assertEqual(list(STEPS[:3]), self.events)
                self.assertEqual(self.pointer, self.record("active.json"))
                self.assertNotIn("outage_started_at", report)
                self.assertEqual(report, self.record(refresh.SUMMARY))

    def test_outage_preflight_consumes_time_and_refresh_pauses_before_stop(
        self,
    ):
        self.inference_changed = True
        self.to_stop = INFERENCE
        elapsed = 99_000 * 10**9
        with (
            patch.object(lifecycle.time, "monotonic", return_value=99_000),
            patch.object(
                refresh,
                "monotonic_ns",
                side_effect=[elapsed, elapsed, elapsed + 1_000 * 10**9],
            ),
        ):
            report = self.refresh(
                self.changed_rows(),
                allow_inference_outage=True,
                deadline_seconds=11_000,
            )
        self.assertEqual(100_800, self.preflight_deadline)
        self.assertEqual("paused", report["status"])
        self.assertEqual("refresh_cutover_deadline", report["reason"])
        self.assertEqual(list(OUTAGE_STEPS[:4]), self.events)
        self.assertEqual(self.pointer, self.record("active.json"))
        self.assertNotIn("outage_started_at", report)

    def test_short_remaining_budget_caps_preflight_transport(self):
        self.inference_changed = True
        self.to_stop = INFERENCE
        with (
            patch.object(lifecycle.time, "monotonic", return_value=10_000),
            patch.object(
                refresh,
                "monotonic_ns",
                side_effect=[0, 0, 10_000 * 10**9],
            ),
        ):
            report = self.refresh(
                self.changed_rows(),
                allow_inference_outage=True,
                deadline_seconds=11_000,
            )
        self.assertEqual(11_000, self.preflight_deadline)
        self.assertEqual("paused", report["status"])
        self.assertEqual(self.pointer, self.record("active.json"))

    def test_cutover_proceeds_with_enough_time_left(self):
        now = time.monotonic_ns()
        with patch.object(
            refresh, "monotonic_ns", side_effect=[now, now + 1_800 * 10**9]
        ):
            report = self.refresh(self.changed_rows(), deadline_seconds=10_800)
        self.assertEqual("refreshed", report["status"])
        self.assertEqual(list(STEPS), self.events)

    def test_each_failure_stops_at_its_step_without_retry_or_removal(self):
        # site_offline: False while a gateway serves, None while a gateway
        # step's outcome is unknown, True between stop and activation.
        switch = dict.fromkeys(STEPS, False) | {"switch-gateway": None}
        outage = dict.fromkeys(OUTAGE_STEPS, True) | {
            "stage-catalog": False,
            "prepare-query": False,
            "build-images": False,
            "cutover-preflight": False,
            "stop-gateway": None,
            "activate-gateway": None,
            "stop-catalog": False,
        }
        for to_stop, steps, expected, first in (
            (None, STEPS, switch, "switch-gateway"),
            (INFERENCE, OUTAGE_STEPS, outage, "stop-gateway"),
        ):
            for index, name in enumerate(steps):
                with self.subTest(path=first, step=name):
                    self.new_case()
                    self.inference_changed = to_stop is not None
                    self.to_stop = to_stop
                    self.failing = name
                    self.assert_stops_at(steps, index, expected, first)

    def assert_stops_at(self, steps, index, expected, first):
        """One failing step: the run stops there and pauses the next."""
        name = steps[index]
        with self.assertRaises(StepFailure):
            self.refresh(self.changed_rows(), allow_inference_outage=True)
        self.assertEqual(list(steps[: index + 1]), self.events)
        summary = self.record(refresh.SUMMARY)
        self.assertEqual(
            {
                "status": "failed",
                "failed_step": name,
                "error_type": "StepFailure",
                "site_offline": expected[name],
            },
            {
                key: summary.get(key)
                for key in (
                    "status",
                    "failed_step",
                    "error_type",
                    "site_offline",
                )
            },
        )
        self.assertNotIn("private detail", json.dumps(summary))
        failed = summary["steps"][-1]
        self.assertEqual((name, "failed"), (failed["step"], failed["status"]))
        self.assertGreaterEqual(failed["seconds"], 0)
        # Nothing is rolled back: the changed candidate stays.
        self.assertNotEqual(
            self.pointer["bundle_id"],
            self.record("candidate.json")["bundle_id"],
        )
        active = self.record("active.json")
        if index <= steps.index(first):
            self.assertEqual(self.pointer, active)
        elif first == "switch-gateway" or name == "stop-catalog":
            self.assertNotEqual(self.pointer, active)
        else:
            self.assertIsNone(active)
        # The summary keeps the failure while later runs pause.
        if name == "cutover-preflight":
            status = lifecycle.status(self.config)
            self.assertEqual("active_recorded", status["status"])
            self.assertEqual(name, status["warnings"][0]["failed_step"])
        self.events = []
        report = self.refresh(self.changed_rows())
        self.assertEqual(
            ("paused", "refresh_candidate_pending")
            if name == "cutover-preflight"
            else ("paused", "refresh_recovery_required"),
            (report["status"], report["reason"]),
        )
        self.assertEqual([], self.events)
        self.assertEqual(name, report["last_failure"]["failed_step"])

    def test_release_failure_on_outage_path_leaves_slot_for_recovery(self):
        self.inference_changed = True
        self.to_stop = INFERENCE
        failure = ReleaseError("release_acceptance_blocked")
        failure.failed_release_slot = (
            "release-" + "9" * 12 + "-" + REVISION[:12]
        )
        failure.failed_api = "f" * 64

        def fail(_config, store, _revision, **_options):
            self.assert_locked(store)
            with operation(store, "start-release", REVISION):
                raise failure

        with (
            patch.object(lifecycle, "_start_release_locked", side_effect=fail),
            patch.object(lifecycle, "stop_release") as stop,
            self.assertRaises(ReleaseError) as caught,
        ):
            self.refresh(self.changed_rows(), allow_inference_outage=True)
        self.assertIs(caught.exception, failure)
        stop.assert_not_called()
        summary = self.record(refresh.SUMMARY)
        self.assertEqual(summary["failed_step"], "start-release")
        self.assertEqual(summary["path"], "outage")
        self.assertIs(summary["site_offline"], True)

    def test_a_failed_sync_changes_neither_candidate_nor_route(self):
        self.closed_metadata_runs(127)
        candidate = self.record("candidate.json")

        def broken(_start, _size, _deadline):
            raise OSError("source unavailable")

        with (
            patch.object(time, "sleep") as sleep,
            self.assertRaises(source.MetadataSourceError),
        ):
            lifecycle.refresh_catalog(self.config, fetch=broken)
        self.assertEqual(2, sleep.call_count)
        self.assertEqual([], self.events)
        self.assertEqual(candidate, self.record("candidate.json"))
        self.assertEqual(self.pointer, self.record("active.json"))
        summary = self.record(refresh.SUMMARY)
        self.assertEqual(
            ("failed", "sync", False),
            (
                summary["status"],
                summary["failed_step"],
                summary["site_offline"],
            ),
        )
        self.assertEqual(2, summary["retry_count"])
        status = lifecycle.status(self.config)
        self.assertEqual("active_recorded", status["status"])
        self.assertEqual(
            [
                {
                    "code": "refresh_last_failed",
                    "failed_step": "sync",
                    "error_code": "source_connection_failed",
                }
            ],
            status["warnings"],
        )
        self.assertEqual(
            "refresh_changed_limit",
            self.refresh(self.changed_rows(), max_changed=0)["reason"],
        )
        self.assertEqual(
            status["warnings"], lifecycle.status(self.config)["warnings"]
        )
        with (
            patch.object(time, "sleep"),
            self.assertRaises(source.MetadataSourceError),
        ):
            lifecycle.refresh_catalog(self.config, fetch=broken)
        failures = self.record(refresh.SUMMARY)["prepublication_sync_ids"]
        self.assertEqual(2, len(set(failures)))
        self.assertEqual(
            "active_recorded", lifecycle.status(self.config)["status"]
        )
        self.assertEqual("unchanged", self.refresh()["status"])
        self.assertEqual(
            "active_recorded", lifecycle.status(self.config)["status"]
        )
        self.assertNotIn("warnings", lifecycle.status(self.config))

    def test_standalone_failure_requires_recovery_with_or_without_warning(
        self,
    ):
        broken = Mock(
            side_effect=source.MetadataSourceError("synthetic invalid page")
        )
        for prior_refresh in (False, True):
            with self.subTest(prior_refresh=prior_refresh):
                self.new_case()
                if prior_refresh:
                    with self.assertRaises(source.MetadataSourceError):
                        lifecycle.refresh_catalog(self.config, fetch=broken)
                    self.assertEqual(
                        "active_recorded",
                        lifecycle.status(self.config)["status"],
                    )
                with self.assertRaises(source.MetadataSourceError):
                    lifecycle.sync_metadata(self.config, fetch=broken)
                status = lifecycle.status(self.config)
                self.assertEqual("recovery_required", status["status"])
                self.assertEqual(
                    ["operation_failed"], status["recovery_reasons"]
                )
                self.assertEqual(prior_refresh, "warnings" in status)

    def archived_operations(self, revision):
        revision_check = subprocess.run(
            ["git", "cat-file", "-e", revision + "^{commit}"],
            capture_output=True,
        )
        if revision_check.returncode:
            self.skipTest("legacy source revision unavailable in checkout")
        old = self.root / "legacy"
        old.mkdir(mode=0o700)
        archive = subprocess.check_output(
            ["git", "archive", revision, "search", "scripts"]
        )
        with tarfile.open(fileobj=io.BytesIO(archive)) as files:
            files.extractall(old, filter="data")
        return old

    def test_retired_legacy_refresh_failure_does_not_block_next_run(self):
        operations = (
            self.archived_operations(LEGACY_REFRESH_REVISION)
            / "search/operations"
        )
        legacy_run = runpy.run_path(str(operations / "refresh.py"))["Run"]
        legacy_retire = runpy.run_path(
            str(operations / "deployment/teardown.py")
        )["retire_receipts"]
        self.failing = "prepare-query"
        with locked_state(self.config) as store:
            run = legacy_run(store, REVISION)
            with self.assertRaises(StepFailure):
                run.step(
                    "prepare-query", lambda: self.step(store, self.failing)
                )
            self.assertEqual(
                1, legacy_retire(self.config, store)["counts"]["failed"]
            )

        with self.subTest(check="status"):
            status = lifecycle.status(self.config)
            self.assertEqual("failed", status["catalog_refresh"]["status"])
            self.assertEqual("active_recorded", status["status"])
        with self.subTest(check="paused refresh carries the old summary"):
            self.standby = {"bundle_id": "fixture"}
            self.assertEqual("refresh_rollback_open", self.refresh()["reason"])
            self.assertEqual(
                "active_recorded", lifecycle.status(self.config)["status"]
            )
        with self.subTest(check="next scheduled refresh"):
            self.standby = None
            self.assertEqual("unchanged", self.refresh()["status"])

    def test_legacy_status_and_retire_read_new_failed_sync(self):
        old = self.archived_operations(LEGACY_REVISION)

        def build_legacy(snapshot, output):
            result = subprocess.run(
                [
                    sys.executable,
                    "-E",
                    "-S",
                    "-B",
                    "-m",
                    "search.catalog.build",
                    "build",
                    "--input",
                    str(snapshot),
                    "--output-root",
                    str(output),
                ],
                cwd=old,
                capture_output=True,
                check=True,
            )
            return json.loads(result.stdout)

        # The previous release still routes its own sealed catalog when a
        # refresh fails before publishing a new bundle.
        with patch.object(builder, "build_bundle", side_effect=build_legacy):
            self.new_case()
        with self.assertRaises(source.MetadataSourceError):
            lifecycle.sync_metadata(
                self.config,
                fetch=Mock(side_effect=source.MetadataSourceError("fixture")),
            )
        for path in self.config.model_roots().values():
            path.mkdir(mode=0o700)
        settings = self.root / "reader.json"
        settings.touch(mode=0o600)
        settings.write_text(json.dumps(self.config.to_dict()))
        for command, exit_code, expected in (
            ("status", 1, "recovery_required"),
            ("retire-receipts", 0, "receipts_retired"),
        ):
            with self.subTest(command=command):
                result = subprocess.run(
                    [
                        sys.executable,
                        "-E",
                        "-S",
                        "-B",
                        "scripts/depositarai.py",
                        "--config",
                        str(settings),
                        command,
                    ],
                    cwd=old,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(exit_code, result.returncode, result.stderr)
                self.assertTrue(result.stdout, result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(expected, report["status"])
                if command == "retire-receipts":
                    self.assertEqual(1, report["counts"]["failed"])

    def test_closed_source_diagnostics_in_all_failure_receipts(self):
        fixture = "https://example.test/private/body-secret"
        for mode, code, retries in (
            ("count", "source_count_changed", 2),
            ("content", "source_content_changed", 2),
            ("timeout", "timeout", 2),
            ("server", "source_http_5xx", 2),
            ("connection", "source_connection_failed", 2),
            ("http_4xx", "source_http_status", 0),
            ("certificate", "source_tls_certificate", 0),
            ("clock_invalid", "clock_invalid", 0),
            ("clock_reversed", "clock_reversed", 0),
            ("shape", "source_incomplete", 0),
            ("missing", "source_page_missing", 2),
            ("oversized", "source_incomplete", 0),
            ("duplicate_key", "source_json_invalid", 0),
            ("duplicate_id", "source_id_order", 0),
            ("malformed_json", "source_json_invalid", 0),
            ("invalid_record", "source_record_invalid", 0),
        ):
            with self.subTest(mode=mode):
                self.new_case()
                fetch = Mock(side_effect=self.source_failure(mode, fixture))
                with (
                    patch.object(time, "sleep") as sleep,
                    self.assertRaises(source.MetadataSourceError),
                ):
                    lifecycle.refresh_catalog(self.config, fetch=fetch)
                self.assertEqual(retries, sleep.call_count)
                self.assertEqual(
                    (1 + retries) * (4 if mode in ("count", "content") else 1),
                    fetch.call_count,
                )
                self.assert_source_failure(code, retries, fixture)

    def source_failure(self, mode, fixture):
        fetch = fetcher(self.rows)
        bad = {
            "count": fetcher(self.rows[:-1]),
            "content": fetcher(self.changed_rows()),
            "timeout": TimeoutError(fixture),
            "server": HTTPError(fixture, 503, fixture, None, io.BytesIO()),
            "connection": URLError(ConnectionResetError(fixture)),
            "http_4xx": HTTPError(fixture, 403, fixture, None, io.BytesIO()),
            "certificate": URLError(SSLCertVerificationError(fixture)),
            "clock_invalid": source.MetadataSourceError(
                fixture, code="clock_invalid"
            ),
            "clock_reversed": source.MetadataSourceError(
                fixture, code="clock_reversed"
            ),
            "shape": {"count": -1, "results": []},
            "missing": {"count": 2, "results": []},
            "oversized": {"count": 10001, "results": []},
            "duplicate_key": b'{"key": 1, "key": 2}',
            "duplicate_id": {"count": 2, "results": [self.rows[0]] * 2},
            "malformed_json": fixture.encode(),
            "invalid_record": {"count": 1, "results": [{"id": fixture}]},
        }[mode]
        scans = 0

        def broken(after_id, size, deadline):
            nonlocal scans
            if isinstance(bad, Exception):
                raise bad
            if callable(bad):
                if after_id is None:
                    scans += 1
                return (fetch if scans % 2 else bad)(after_id, size, deadline)
            if isinstance(bad, bytes):
                with patch.object(source, "_read_page", return_value=bad):
                    return source.fetch_page(after_id, size, deadline)
            return bad

        return broken

    def assert_source_failure(self, code, retries, fixture):
        summary = self.record(refresh.SUMMARY)
        self.assertEqual(
            (
                False,
                {
                    "code": "refresh_last_failed",
                    "error_code": code,
                    "failed_step": "sync",
                },
            ),
            refresh.failure_status(summary),
        )
        operation_id = summary["sync_operation_id"]
        (operation_failure,) = (
            receipt
            for receipt in self.receipts()
            if receipt["status"] == "failed"
        )
        self.assertEqual(
            {
                "schema_version": 1,
                "operation": "sync",
                "source_revision": REVISION,
                "status": "failed",
                "active_changed": False,
                "error_type": summary["error_type"],
            },
            operation_failure,
        )
        self.assertEqual(
            operation_failure, self.record(f"op-{operation_id}.json")
        )
        diagnostic_name = sync_failure_name(operation_id)
        diagnostic = self.record(diagnostic_name)
        self.assertEqual(operation_id, diagnostic["operation_id"])
        self.assertEqual(
            0o600,
            (self.config.state_root / diagnostic_name).stat().st_mode & 0o777,
        )
        (cache_failure,) = (self.config.state_root / "cache/runs").glob(
            "*/failure.json"
        )
        cache_receipt = json.loads(cache_failure.read_bytes())
        for record, code_field in (
            (summary, "error_code"),
            (diagnostic, "error_code"),
            (cache_receipt, "failure_code"),
        ):
            self.assertEqual(code, record[code_field])
            self.assertEqual(retries, record["retry_count"])
            self.assertEqual(
                cache_receipt["retry_reasons"], record["retry_reasons"]
            )
            self.assertEqual(
                sync.FAILURE_DESCRIPTIONS[code], record["error_description"]
            )
            self.assertNotIn(fixture, json.dumps(record))
            self.assertNotIn(str(self.root), json.dumps(record))
        for attempt, reason in enumerate(cache_receipt["retry_reasons"], 1):
            self.assertEqual(
                {"attempt", "error_code", "elapsed_seconds"}, set(reason)
            )
            self.assertEqual(attempt, reason["attempt"])
            self.assertEqual(code, reason["error_code"])
            self.assertGreaterEqual(reason["elapsed_seconds"], 0.0)
        self.assertEqual(retries, len(cache_receipt["retry_reasons"]))
        for record in (summary, diagnostic):
            self.assertEqual(
                cache_receipt.get("source_count_checks"),
                record.get("source_count_checks"),
            )

    def test_transient_download_restarts_both_scans_and_continues(self):
        rows = self.changed_rows()
        fetch = fetcher(rows)
        page = fetch(None, len(rows), None)
        short_page = keyset_page(rows[:-1], None, len(rows))
        empty = keyset_page([], None, len(rows))
        fixture = "https://example.test/private/body-secret"
        responses = iter(
            [
                short_page,
                empty,
                page,
                empty,
                TimeoutError(fixture),
                page,
                empty,
                page,
                empty,
            ]
        )
        now = 1000.0

        def read(*_args):
            nonlocal now
            now += 2
            response = next(responses)
            if isinstance(response, Exception):
                raise response
            return response

        def wait(seconds):
            nonlocal now
            now += seconds

        fetch = Mock(side_effect=read)
        with (
            patch.object(time, "monotonic", side_effect=lambda: now),
            patch.object(time, "sleep", side_effect=wait) as sleep,
            patch.object(
                sync.random, "uniform", side_effect=[0.75, 1.75]
            ) as jitter,
        ):
            report = lifecycle.refresh_catalog(self.config, fetch=fetch)
        self.assertEqual("refreshed", report["status"])
        self.assertEqual(list(STEPS), self.events)
        self.assertEqual(
            [
                None,
                rows[-2]["id"],
                None,
                rows[-1]["id"],
                None,
                None,
                rows[-1]["id"],
                None,
                rows[-1]["id"],
            ],
            [call.args[0] for call in fetch.call_args_list],
        )
        self.assertEqual(
            {fetch.call_args.args[2]},
            {call.args[2] for call in fetch.call_args_list},
        )
        self.assertEqual(
            [(0.5, 1), (1, 2)], [call.args for call in jitter.call_args_list]
        )
        self.assertEqual(
            [(0.75,), (1.75,)], [call.args for call in sleep.call_args_list]
        )
        self.assertEqual(2, report["steps"][1]["retry_count"])
        result = (
            self.config.state_root
            / "cache/runs"
            / report["sync_run"]
            / "result.json"
        )
        receipt = json.loads(result.read_bytes())
        self.assertEqual(2, receipt["retry_count"])
        self.assertEqual(
            [
                {
                    "attempt": 1,
                    "error_code": "source_count_changed",
                    "elapsed_seconds": 8.0,
                },
                {
                    "attempt": 2,
                    "error_code": "timeout",
                    "elapsed_seconds": 2.0,
                },
            ],
            receipt["retry_reasons"],
        )
        self.assertEqual(
            receipt["retry_reasons"], report["steps"][1]["retry_reasons"]
        )
        self.assertNotIn(fixture, result.read_text())

    def test_local_timeout_keeps_retry_evidence_in_failure_receipts(self):
        now = 1000.0
        fetch_page = fetcher(self.changed_rows())
        build_bundle = sync.builder.build_bundle

        def read(*args):
            nonlocal now
            if fetch.call_count == 1:
                now += 2.5
                raise TimeoutError("https://example.test/private/body-secret")
            return fetch_page(*args)

        def build(*args, **kwargs):
            nonlocal now
            now += 18
            return build_bundle(*args, **kwargs)

        fetch = Mock(side_effect=read)
        with (
            patch.object(time, "monotonic", side_effect=lambda: now),
            patch.object(refresh, "monotonic_ns", return_value=10**12),
            patch.object(time, "sleep"),
            patch.object(sync.builder, "build_bundle", side_effect=build),
            self.assertRaises(sync.ObservationError),
        ):
            lifecycle.refresh_catalog(
                self.config, fetch=fetch, deadline_seconds=20
            )
        self.assert_source_failure(
            "timeout", 1, "https://example.test/private/body-secret"
        )
        self.assertEqual(
            2.5,
            self.record(refresh.SUMMARY)["retry_reasons"][0][
                "elapsed_seconds"
            ],
        )

    def test_retry_uses_the_remaining_refresh_budget(self):
        time_now = 10_000.0

        def late(*_args):
            nonlocal time_now
            time_now += 0.75
            raise TimeoutError()

        fetch = Mock(side_effect=late)
        with (
            patch.object(time, "monotonic", side_effect=lambda: time_now),
            patch.object(refresh, "monotonic_ns", return_value=10_000 * 10**9),
            patch.object(time, "sleep") as sleep,
            self.assertRaises(source.MetadataSourceError),
        ):
            lifecycle.refresh_catalog(
                self.config, fetch=fetch, deadline_seconds=1
            )
        self.assertEqual(1, fetch.call_count)
        self.assertEqual(10_001, fetch.call_args.args[2])
        sleep.assert_not_called()
        self.assert_source_failure("timeout", 0, "PRIVATE_SOURCE_FIXTURE")

    def test_failed_preflight_warns_without_blocking_the_next_refresh(self):
        error = ProductLifecycleError("product_refresh_targets_invalid")
        with (
            patch.object(lifecycle, "_refresh_preflight", side_effect=error),
            self.assertRaises(ProductLifecycleError),
        ):
            self.refresh(
                describe=lambda exc: cli._operator_error_code(
                    exc, "refresh-catalog"
                )
            )
        status = lifecycle.status(self.config)
        self.assertEqual("active_recorded", status["status"])
        self.assertEqual(
            "product_refresh_targets_invalid",
            status["warnings"][0]["error_code"],
        )
        self.assertEqual("unchanged", self.refresh()["status"])

    def test_failure_during_candidate_publication_requires_recovery(self):
        publish = lifecycle._publish_candidate
        fetch_page = fetcher(self.changed_rows())

        def fail_after_write(*args):
            publish(*args)
            raise OSError("private storage diagnostic")

        def read(*args):
            if fetch.call_count == 1:
                raise ConnectionResetError()
            return fetch_page(*args)

        fetch = Mock(side_effect=read)
        with (
            patch.object(
                lifecycle, "_publish_candidate", side_effect=fail_after_write
            ),
            patch.object(time, "sleep"),
            self.assertRaises(OSError),
        ):
            lifecycle.refresh_catalog(self.config, fetch=fetch)
        status = lifecycle.status(self.config)
        self.assertEqual("recovery_required", status["status"])
        summary = status["catalog_refresh"]
        self.assertTrue(summary["candidate_publish_started"])
        diagnostic = self.record(
            sync_failure_name(summary["sync_operation_id"])
        )
        self.assertEqual(1, diagnostic["retry_count"])
        self.assertEqual(diagnostic["retry_reasons"], summary["retry_reasons"])
        self.assertEqual(
            "source_connection_failed",
            diagnostic["retry_reasons"][0]["error_code"],
        )
        self.assertEqual(self.pointer, status["active_release"])
        self.assertNotEqual(
            self.pointer["bundle_id"], status["candidate"]["bundle_id"]
        )
        self.assertNotIn("private storage diagnostic", json.dumps(status))

    def test_failure_after_successful_sync_before_next_operation_receipt(self):
        with (
            patch.object(
                lifecycle, "_stage_synced_locked", side_effect=StepFailure
            ),
            self.assertRaises(StepFailure),
        ):
            self.refresh(self.changed_rows())
        summary = self.record(refresh.SUMMARY)
        self.assertEqual(
            ("sync", "ready"),
            tuple(summary["steps"][1][key] for key in ("step", "status")),
        )
        self.assertFalse(summary["site_offline"])
        self.assertFalse(summary["active_changed"])
        self.assertTrue(
            all(receipt["status"] == "staged" for receipt in self.receipts())
        )
        self.assertEqual(
            "recovery_required", lifecycle.status(self.config)["status"]
        )
        self.assertEqual("refresh_recovery_required", self.refresh()["reason"])
        retired = lifecycle.retire_receipts(self.config)["retired"]
        self.assertTrue(
            (self.config.state_root / retired / refresh.SUMMARY).is_file()
        )
        self.assertEqual(
            "active_recorded", lifecycle.status(self.config)["status"]
        )

    def test_timeout_on_first_source_read_retries_and_refreshes(self):
        fetch_page = fetcher(self.changed_rows())

        def read(*args):
            if fetch.call_count == 1:
                raise TimeoutError()
            return fetch_page(*args)

        fetch = Mock(side_effect=read)
        with patch.object(time, "sleep") as sleep:
            report = lifecycle.refresh_catalog(self.config, fetch=fetch)
        self.assertEqual("refreshed", report["status"])
        self.assertEqual(list(STEPS), self.events)
        self.assertEqual(1, report["steps"][1]["retry_count"])
        self.assertEqual(
            [None, None], [call.args[0] for call in fetch.call_args_list[:2]]
        )
        sleep.assert_called_once()
        with locked_state(self.config) as store:
            self.assertTrue(
                all(
                    row["status"] == "staged"
                    for row in operation_receipts(store)
                )
            )

    def test_a_busy_lock_skips_the_run_without_reading_or_writing(self):
        before = self.receipts()
        with locked_state(self.config):
            report = self.refresh(self.changed_rows())
        self.assertEqual(
            {
                "schema_version": 1,
                "status": "skipped",
                "reason": "product_operation_busy",
            },
            report,
        )
        self.assertEqual([], self.events)
        self.assertEqual(before, self.receipts())
        self.assertIsNone(self.record(refresh.SUMMARY))

    def test_a_change_past_a_limit_pauses_before_publishing(self):
        for rows, options, reason, diff in (
            (
                self.rows[:2],
                {"max_missing": 0},
                "refresh_missing_limit",
                {"added": 0, "missing": 1, "changed": 0},
            ),
            (
                self.changed_rows(2),
                {"max_changed": 1},
                "refresh_changed_limit",
                {"added": 0, "missing": 0, "changed": 2},
            ),
        ):
            with self.subTest(reason=reason):
                self.new_case()
                candidate = self.record("candidate.json")
                report = self.refresh(rows, **options)
                self.assertEqual(
                    ("paused", reason, diff),
                    (report["status"], report["reason"], report["diff"]),
                )
                self.assertEqual([], self.events)
                self.assertEqual(candidate, self.record("candidate.json"))
                self.assertEqual(self.pointer, self.record("active.json"))
                # The full diff stays in the sync run's result.
                result = (
                    self.config.state_root
                    / "cache/runs"
                    / report["sync_run"]
                    / "result.json"
                )
                self.assertEqual(
                    diff,
                    {
                        key: len(value)
                        for key, value in json.loads(
                            result.read_text(encoding="utf-8")
                        )["diff"].items()
                        if key in diff
                    },
                )
                # A paused run is not sticky; the default limits accept it.
                self.assertEqual("refreshed", self.refresh(rows)["status"])

    def unroute(self):
        os.unlink(self.config.state_root / "active.json")

    def fill_metadata_runs(self):
        # An interrupted sync can leave its directory without a result.
        for index in range(127):
            os.mkdir(
                self.config.state_root / f"cache/runs/{index:032x}", 0o700
            )

    def closed_metadata_runs(self, count, *, bundles=None):
        root = self.config.state_root / "cache/runs"
        for path in root.iterdir():
            os.utime(path, (1, 1))
        paths = []
        for index in range(count):
            path = root / f"{count - index:032x}"
            path.mkdir(mode=0o700)
            value = (bundles or {}).get(index, {})
            self.write_test_record(
                path / "result.json", {"run_id": path.name, **value}
            )
            os.utime(path, (index + 2, index + 2))
            paths.append(path)
        return paths

    def test_full_metadata_store_archives_oldest_and_syncs(self):
        candidate = self.record("candidate.json")
        identity = lifecycle._outcome(candidate)
        runs = self.closed_metadata_runs(
            127, bundles=dict.fromkeys(range(127), identity)
        )
        self.write(
            "candidate.json",
            {**candidate, "receipt_path": str(runs[0] / "result.json")},
        )
        self.write(
            refresh.SUMMARY, {"status": "unchanged", "sync_run": runs[1].name}
        )
        self.assertEqual(
            {"count": 128, "limit": 128},
            lifecycle.status(self.config)["metadata_runs"],
        )

        retire = teardown._retire

        def retire_locked(store, *args):
            self.assert_locked(store)
            with self.assertRaisesRegex(ValueError, "another metadata sync"):
                with sync.locked_cache(store.root / "cache"):
                    pass
            return retire(store, *args)

        with patch.object(teardown, "_retire", side_effect=retire_locked):
            report = self.refresh()

        self.assertEqual("unchanged", report["status"])
        self.assertEqual(
            [refresh.RETIRE_METADATA, "preflight", "sync"],
            [step["step"] for step in report["steps"]],
        )
        archive = (
            self.config.state_root
            / report["metadata_run_retirement"]["retired"]
        )
        self.assertEqual("0001-receipts", archive.name)
        self.assertEqual(
            {
                "schema_version": 1,
                "kind": "receipts",
                "metadata_runs": [runs[2].name],
            },
            json.loads((archive / "retired.json").read_bytes()),
        )
        self.assertTrue((archive / runs[2].name / "result.json").is_file())
        self.assertFalse(runs[2].exists())
        self.assertTrue(all(path.is_dir() for path in (*runs[:2], *runs[3:])))
        self.assertTrue(Path(candidate["receipt_path"]).is_file())
        with locked_state(self.config) as store:
            teardown.verify_retired(store, reserve=1)
        self.assertEqual(
            {"count": 128, "limit": 128},
            lifecycle.status(self.config)["metadata_runs"],
        )

    def test_full_metadata_store_keeps_recent_sixteen(self):
        runs = self.closed_metadata_runs(16)
        before = self.receipts()
        with patch.object(sync, "MAX_RUNS", 17):
            report = self.refresh()
        self.assertEqual(
            ("paused", "refresh_metadata_runs_full"),
            (report["status"], report["reason"]),
        )
        self.assertEqual(before, self.receipts())
        self.assertTrue(all(path.is_dir() for path in runs))
        self.assertFalse((self.config.state_root / teardown.RETIRED).exists())

    def test_metadata_below_limit_is_not_archived(self):
        runs = self.closed_metadata_runs(126)
        self.assertEqual("unchanged", self.refresh()["status"])
        self.assertTrue(all(path.is_dir() for path in runs))
        self.assertFalse((self.config.state_root / teardown.RETIRED).exists())

    def test_metadata_retention_keeps_binding_and_receipt_bundle_provenance(
        self,
    ):
        for previous in (False, True):
            with self.subTest(previous=previous):
                self.new_case()
                self.assert_binding_runs_kept(previous)

    def assert_binding_runs_kept(self, previous):
        # Bindings and operation receipts can lack a direct path to a run.
        identities = [
            {"bundle_id": f"{i:064x}", "manifest_sha256": f"{i + 1:064x}"}
            for i in range(1, 5)
        ]
        runs = self.closed_metadata_runs(
            127, bundles={i: value for i, value in enumerate(identities)}
        )
        root = self.config.state_root
        self.write("active.json", {**self.pointer, **identities[0]})
        for name, identity in zip(
            (bindings.ROUTED, bindings.STANDBY), identities[1:3]
        ):
            directory = root / name
            directory.mkdir(mode=0o700)
            slot = "release-" + name
            project = {"release_project": "depositar-ai-" + slot}
            self.write_test_record(directory / "intent.json", project)
            release = root / "releases" / slot
            release.mkdir(mode=0o700)
            self.write_test_record(
                release / "lease.json", {**project, **identity}
            )
        if previous:
            self.write_test_record(
                root / bindings.STANDBY / bindings.PREVIOUS, {}
            )
        with locked_state(self.config) as store:
            with operation(store, "sync", REVISION) as outcome:
                outcome.update(identities[3])
            report = retention.retire(store)
        self.assertEqual("metadata_runs_retired", report["status"])
        self.assertTrue(all(path.is_dir() for path in runs[:4]))
        self.assertFalse(runs[4].exists())

    def test_full_metadata_store_preserves_unfinished_operation(self):
        runs = self.closed_metadata_runs(127)
        receipt = "op-" + "b" * 32 + ".json"
        self.write(
            receipt,
            {
                "schema_version": 1,
                "operation": "sync",
                "source_revision": REVISION,
                "status": "started",
                "active_changed": False,
            },
        )
        report = self.refresh()
        self.assertEqual("refresh_recovery_required", report["reason"])
        self.assertTrue(all(path.is_dir() for path in runs))
        self.assertEqual("started", self.record(receipt)["status"])
        self.assertFalse((self.config.state_root / teardown.RETIRED).exists())

    def test_metadata_retention_keeps_latest_and_origin_for_ttl(self):
        root = self.config.state_root
        cache = root / "cache"
        origin = sync.sync(cache, fetch=fetcher(self.changed_rows()))
        latest = sync.sync(
            cache, ttl_seconds=3600, fetch=Mock(side_effect=AssertionError)
        )
        runs = self.closed_metadata_runs(125)
        with locked_state(self.config) as store:
            report = retention.retire(store)
        self.assertEqual("metadata_runs_retired", report["status"])
        self.assertFalse(runs[0].exists())
        self.assertTrue(Path(origin["receipt_path"]).is_file())
        self.assertTrue(Path(latest["receipt_path"]).is_file())
        cached = sync.sync(
            cache, ttl_seconds=3600, fetch=Mock(side_effect=AssertionError)
        )
        self.assertTrue(cached["cache_hit"])

    def open_rollback(self):
        self.standby = {"release_project": "depositar-ai-release-x"}

    def route_other_revision(self):
        self.write("active.json", {**self.pointer, "revision": "c" * 40})

    def route_other_bundle(self):
        self.write("active.json", {**self.pointer, "bundle_id": "f" * 64})

    def add_release(self):
        os.mkdir(self.config.state_root / "releases/release-x", 0o700)

    def fill_catalog_slots(self, stopped=0):
        plan = self.record("index-candidate.json")
        slot = self.config.state_root / "catalogs" / self.catalog_slot
        self.write_test_record(slot / "plan.json", plan)
        gateway = self.config.state_root / "gateway"
        gateway.mkdir(mode=0o700)
        self.write_test_record(
            gateway / "intent.json",
            {"release_project": self.pointer["release_project"]},
        )
        self.write_test_record(
            self.config.state_root
            / "releases"
            / self.release_slot
            / "lease.json",
            {
                "release_project": self.pointer["release_project"],
                "catalog_project": plan["project"],
                "bundle_id": self.pointer["bundle_id"],
                "manifest_sha256": self.pointer["manifest_sha256"],
            },
        )
        for index in range(15 - stopped):
            name = f"{index:012x}-{'0' * 12}"
            child = self.config.state_root / "catalogs" / name
            child.mkdir(mode=0o700)
            self.write_test_record(
                child / "plan.json",
                {"project": "depositar-ai-catalog-" + name},
            )

    @staticmethod
    def write_test_record(path, value):
        path.write_bytes(private_io.canonical(value))
        path.chmod(0o600)

    def full_store_with_retirement_candidates(self):
        self.fill_catalog_slots(stopped=4)
        fixture = test_catalog_stop.CatalogStopTests()
        fixture.config = self.config
        fixture.docker = test_catalog_stop.FakeDocker()
        fixture.ids = {}
        return fixture.docker, [
            fixture.add_retirement_slot(i) for i in range(1, 5)
        ]

    def test_full_catalog_store_retires_one_before_preflight_and_sync(self):
        docker, (oldest, second, *_recent) = (
            self.full_store_with_retirement_candidates()
        )
        report = self.refresh(self.changed_rows(), docker_runner=docker)
        self.assertEqual("refreshed", report["status"])
        self.assertEqual(
            ["retire-catalogs", "preflight", "sync"],
            [item["step"] for item in report["steps"][:3]],
        )
        (retired,) = report["catalog_retirement"]["retired"]
        self.assertEqual(oldest, retired["slot"])
        self.assertIsNone(self.record(CATALOG_RETIREMENT))
        root = self.config.state_root
        self.assertTrue(
            (root / retired["archive"] / "retirement.json").exists()
        )
        self.assertFalse((root / "catalogs" / oldest).exists())
        self.assertTrue((root / "catalogs" / second).exists())
        self.assertNotIn(retired["volume"], docker.volumes)
        self.assertIn("stage-catalog", self.events)

    def test_full_metadata_and_catalog_stores_can_both_make_room(self):
        self.closed_metadata_runs(127)
        docker, _ = self.full_store_with_retirement_candidates()
        report = self.refresh(docker_runner=docker)
        self.assertEqual("unchanged", report["status"])
        self.assertEqual(
            [refresh.RETIRE_METADATA, "retire-catalogs", "preflight", "sync"],
            [item["step"] for item in report["steps"]],
        )

    def test_full_catalog_refresh_capacity_refusal_and_pending_attention(self):
        docker, (oldest, second, *_recent) = (
            self.full_store_with_retirement_candidates()
        )
        outsider = docker.container("unrelated", "search")
        docker.containers[outsider].update(
            status="created",
            mounts=[
                {
                    "Type": "bind",
                    "Source": str(self.config.state_root / "docker-fixture"),
                }
            ],
        )
        refused = self.refresh(docker_runner=docker)
        self.assertEqual("refresh_catalog_slots_full", refused["reason"])
        docker.partial_mount_inventory = True
        incomplete = self.refresh(docker_runner=docker)
        self.assertEqual("refused", incomplete["catalog_retirement"]["status"])
        docker.partial_mount_inventory = False
        self.assertEqual([], refused["catalog_retirement"]["retired"])
        self.assertIsNone(self.record(CATALOG_RETIREMENT))
        self.assertEqual([], self.events)
        del docker.containers[outsider]
        docker.fail_volume_remove = True
        pending = self.refresh(docker_runner=docker)
        self.assertEqual(
            "refresh_catalog_retirement_pending", pending["reason"]
        )
        self.assertEqual(
            "needs_attention", pending["catalog_retirement"]["status"]
        )
        self.assertEqual(oldest, self.record(CATALOG_RETIREMENT)["slot"])
        status = lifecycle.status(self.config)
        self.assertTrue(status["catalog_retirement_pending"])
        self.assertEqual("needs_attention", status["catalog_retirement"])
        self.assertEqual(self.pointer, self.record("active.json"))
        self.assertTrue(
            (self.config.state_root / "catalogs" / second).exists()
        )
        self.assertEqual([], self.events)
        calls = len(docker.calls)
        self.assertEqual(
            pending["reason"], self.refresh(docker_runner=docker)["reason"]
        )
        self.assertEqual(calls, len(docker.calls))

    def test_full_catalog_refresh_keeps_mounted_slot_and_retires_next(self):
        docker, (protected, eligible, *_recent) = (
            self.full_store_with_retirement_candidates()
        )
        root = self.config.state_root / "catalogs"
        outsider = docker.container("unrelated", "backup")
        docker.containers[outsider].update(
            status="exited",
            mounts=[{"Type": "bind", "Source": str(root / protected)}],
        )
        report = self.refresh(self.changed_rows(), docker_runner=docker)
        self.assertEqual("refreshed", report["status"])
        retirement = report["catalog_retirement"]
        self.assertEqual(
            [eligible], [row["slot"] for row in retirement["retired"]]
        )
        self.assertEqual(
            "volume_in_use",
            {row["slot"]: row["reason"] for row in retirement["kept"]}[
                protected
            ],
        )
        self.assertTrue((root / protected).exists())
        self.assertFalse((root / eligible).exists())
        self.assertIn(
            test_catalog_stop.project(protected) + "-index", docker.volumes
        )
        self.assertIn("stage-catalog", self.events)

    def test_full_catalog_refresh_refuses_retirement_with_missing_bind(self):
        docker, (oldest, *_recent) = (
            self.full_store_with_retirement_candidates()
        )
        root = self.config.state_root
        outsider = docker.container("unrelated", "backup")
        docker.containers[outsider]["mounts"] = [
            {"Type": "bind", "Source": str(root / "vanished")}
        ]
        report = self.refresh(self.changed_rows(), docker_runner=docker)
        self.assertEqual("refresh_catalog_slots_full", report["reason"])
        self.assertEqual(
            {"status": "refused", "reason": "catalog_retire_bind_unverified"},
            report["catalog_retirement"],
        )
        receipt = self.record("retire-catalogs-failure.json")
        self.assertEqual("failed", receipt["status"])
        self.assertEqual(
            "catalog_retire_bind_unverified", receipt["error_code"]
        )
        self.assertIn(
            test_catalog_stop.project(oldest) + "-index", docker.volumes
        )
        self.assertEqual([], self.events)

    def test_full_catalog_refresh_keeps_storage_if_metadata_full_or_late(
        self,
    ):
        for blocker in (
            "metadata",
            "receipts",
            "expired",
            "short",
            "spent_during_checks",
        ):
            with self.subTest(blocker=blocker):
                self.new_case()
                docker, _ = self.full_store_with_retirement_candidates()
                if blocker == "metadata":
                    self.fill_metadata_runs()
                if blocker == "receipts":
                    self.add_sync_receipts(
                        MAX_OPERATIONS - len(self.receipts())
                    )
                names = set((self.config.state_root / "catalogs").iterdir())
                volumes = set(docker.volumes)
                calls = len(docker.calls)
                if blocker == "expired":
                    with patch.object(
                        refresh, "cutover_deadline", return_value=0
                    ):
                        report = self.refresh(docker_runner=docker)
                elif blocker == "spent_during_checks":
                    with patch.object(
                        catalog_retire,
                        "monotonic",
                        side_effect=[0, float("inf")],
                    ):
                        report = self.refresh(
                            docker_runner=docker, deadline_seconds=600
                        )
                else:
                    seconds = 1 if blocker == "short" else None
                    report = self.refresh(
                        docker_runner=docker, deadline_seconds=seconds
                    )
                expected = (
                    "refresh_metadata_runs_full"
                    if blocker == "metadata"
                    else "refresh_catalog_slots_full"
                )
                self.assertEqual(
                    ("paused", expected), (report["status"], report["reason"])
                )
                if blocker in ("expired", "short", "spent_during_checks"):
                    self.assertEqual(
                        "catalog_retire_deadline",
                        report["catalog_retirement"]["reason"],
                    )
                if blocker != "spent_during_checks":
                    self.assertEqual(calls, len(docker.calls))
                self.assertEqual(
                    names, set((self.config.state_root / "catalogs").iterdir())
                )
                self.assertEqual(volumes, set(docker.volumes))
                self.assertIsNone(self.record(CATALOG_RETIREMENT))

    def test_early_catalog_facts_failure_records_preflight_without_docker(
        self,
    ):
        docker, _ = self.full_store_with_retirement_candidates()
        self.assertEqual(
            "unchanged", self.refresh(docker_runner=docker)["status"]
        )
        self.write("candidate.json", {})
        calls = len(docker.calls)
        with self.assertRaisesRegex(
            ProductLifecycleError, "product_candidate_invalid"
        ):
            self.refresh(
                docker_runner=docker,
                describe=lambda error: cli._operator_error_code(
                    error, "refresh-catalog"
                ),
            )
        report = self.record(refresh.SUMMARY)
        self.assertEqual(
            ("failed", "preflight", "product_candidate_invalid"),
            (report["status"], report["failed_step"], report["error_code"]),
        )
        self.assertEqual(calls, len(docker.calls))

    def test_preflight_pauses_before_any_sync(self):
        for prepare, reason in (
            (self.unroute, "refresh_not_routed"),
            (self.open_rollback, "refresh_rollback_open"),
            (self.route_other_revision, "refresh_revision_not_routed"),
            (self.route_other_bundle, "refresh_candidate_pending"),
            (self.add_release, "refresh_release_unrouted"),
            (self.fill_catalog_slots, "refresh_catalog_slots_full"),
            (self.fill_metadata_runs, "refresh_metadata_runs_full"),
        ):
            with self.subTest(reason=reason):
                self.new_case()
                prepare()
                before = self.receipts()
                report = self.refresh(self.changed_rows())
                self.assertEqual(
                    ("paused", reason), (report["status"], report["reason"])
                )
                self.assertEqual(
                    self.capacity_steps(reason),
                    [item["step"] for item in report["steps"]],
                )
                self.assertEqual(before, self.receipts())
                self.assertEqual([], self.events)

    @staticmethod
    def capacity_steps(reason):
        if reason == "refresh_catalog_slots_full":
            return ["retire-catalogs", "preflight"]
        if reason == "refresh_metadata_runs_full":
            return [refresh.RETIRE_METADATA, "preflight"]
        return ["preflight"]

    def write(self, name, value):
        with locked_state(self.config) as store:
            store.write(name, value, replace=True)

    def add_sync_receipts(self, count):
        with locked_state(self.config) as store:
            for _ in range(count):
                with operation(store, "sync", REVISION):
                    pass

    def check_visibility(self, *, public):
        rows = self.rows if public else self.rows[1:]
        state = visibility.PUBLIC if public else visibility.NOT_FOUND
        return lifecycle.check_visibility(
            self.config,
            names=lambda _deadline: {row["name"] for row in rows},
            state=lambda _id, _deadline: state,
            clock=lambda: self.now,
        )

    def assert_visibility_records_a_withdrawal(self):
        before = len(self.receipts())
        report = self.check_visibility(public=False)
        self.assertEqual([IDS[0]], report["withdrawn"])
        receipts = self.receipts()
        self.assertEqual(before + 1, len(receipts))
        self.assertEqual(
            1,
            sum(
                receipt["operation"] == "check-visibility"
                for receipt in receipts
            ),
        )

    def assert_recurring_sync(self, status, reason=None, **options):
        for day in range(1, 31):
            report = self.refresh(**options)
            self.assertEqual(
                (status, reason),
                (report["status"], report.get("reason")),
                f"day {day}",
            )
            self.assertEqual("sync", report["steps"][-1]["step"])
        self.assertEqual([], self.events)
        self.assertEqual(self.pointer, self.record("active.json"))
        self.assert_visibility_records_a_withdrawal()

    def test_unchanged_refreshes_keep_receipt_capacity_for_visibility(self):
        self.add_sync_receipts(120 - len(self.receipts()))
        self.assert_recurring_sync("unchanged")

    def test_review_pauses_keep_receipt_capacity_for_visibility(self):
        self.add_sync_receipts(MAX_OPERATIONS - len(self.receipts()))
        self.assert_recurring_sync(
            "paused",
            "refresh_changed_limit",
            rows=self.changed_rows(),
            max_changed=0,
        )

    def test_next_day_after_cutover_deadline_keeps_withdrawals_working(self):
        with patch.object(
            refresh, "monotonic_ns", return_value=time.monotonic_ns()
        ):
            report = self.refresh(self.changed_rows(), deadline_seconds=1)
        self.assertEqual("refresh_cutover_deadline", report["reason"])
        staged = self.record("candidate.json")
        self.assertNotEqual(self.pointer["bundle_id"], staged["bundle_id"])
        self.add_sync_receipts(MAX_OPERATIONS - len(self.receipts()) - 2)
        self.assertEqual(
            [IDS[0]], self.check_visibility(public=False)["withdrawn"]
        )
        self.assertEqual(
            [IDS[0]], self.check_visibility(public=True)["restored"]
        )
        self.now += 86_400
        self.events.clear()

        self.assert_paused_with_room_for_withdrawal(
            "refresh_candidate_pending"
        )
        self.assertEqual(staged, self.record("candidate.json"))

    def test_full_catalog_slots_and_metadata_runs_keep_withdrawals_working(
        self,
    ):
        for fill, reason in (
            (self.fill_catalog_slots, "refresh_catalog_slots_full"),
            (self.fill_metadata_runs, "refresh_metadata_runs_full"),
        ):
            with self.subTest(reason=reason):
                self.new_case()
                fill()
                self.add_sync_receipts(MAX_OPERATIONS - len(self.receipts()))
                self.assert_paused_with_room_for_withdrawal(reason)

    def assert_paused_with_room_for_withdrawal(self, reason):
        self.assertEqual(MAX_OPERATIONS, len(self.receipts()))
        retire = teardown.retire_receipts

        def retire_locked(config, store):
            self.assert_locked(store)
            return retire(config, store)

        with patch.object(
            teardown, "retire_receipts", side_effect=retire_locked
        ):
            report = self.refresh()
        self.assertEqual(
            ("paused", reason), (report["status"], report["reason"])
        )
        self.assert_visibility_records_a_withdrawal()
        self.assertEqual(
            (
                [refresh.RETIRE_METADATA]
                if reason == "refresh_metadata_runs_full"
                else []
            )
            + ["preflight", "retire-receipts"],
            [item["step"] for item in report["steps"]],
        )
        self.assertEqual([], self.events)
        self.assertEqual(self.pointer, self.record("active.json"))

    def test_recovery_pause_preserves_failed_receipts_when_full(self):
        self.add_sync_receipts(MAX_OPERATIONS - len(self.receipts()) - 1)
        with (
            self.assertRaises(StepFailure),
            locked_state(self.config) as store,
        ):
            with operation(store, "sync", REVISION):
                raise StepFailure("interrupted sync")
        before = self.receipts()
        report = self.refresh()
        self.assertEqual("refresh_recovery_required", report["reason"])
        self.assertEqual(before, self.receipts())
        self.assertFalse((self.config.state_root / teardown.RETIRED).exists())

    def test_receipts_near_the_limit_are_retired_before_sync(self):
        self.add_sync_receipts(126)
        report = self.refresh(self.changed_rows())
        self.assertEqual("refreshed", report["status"])
        self.assertEqual(
            ["preflight", "retire-receipts", "sync", *STEPS],
            [item["step"] for item in report["steps"]],
        )
        self.assertTrue((self.config.state_root / teardown.RETIRED).is_dir())

    def test_a_vector_checkpoint_stops_before_any_release_step(self):
        self.vector_status = "checkpoint"
        report = self.refresh(self.changed_rows())
        self.assertEqual("checkpoint", report["status"])
        self.assertEqual(["stage-catalog"], self.events)
        self.assertEqual(self.pointer, self.record("active.json"))

    def test_status_reports_the_last_run(self):
        self.refresh()
        self.assertEqual(
            "unchanged",
            lifecycle.status(self.config)["catalog_refresh"]["status"],
        )


class ReviewTests(unittest.TestCase):
    def diff(self, **changes):
        return {
            "status": "review_required",
            "added": [],
            "missing": [],
            "changed": [],
            "review_reasons": [],
            **changes,
        }

    def test_review_pauses_for_each_reason_in_order(self):
        changed = {"dataset_id": IDS[0], "fields": ["title"]}
        for diff, expected in (
            (self.diff(status="no_search_change"), ("unchanged", None)),
            (self.diff(added=[IDS[0]]), ("changed", None)),
            (
                self.diff(status="initial_snapshot"),
                ("paused", "refresh_baseline_missing"),
            ),
            (
                self.diff(missing=IDS, changed=[changed] * 3),
                ("paused", "refresh_missing_limit"),
            ),
            (
                self.diff(changed=[changed] * 3),
                ("paused", "refresh_changed_limit"),
            ),
            (
                self.diff(review_reasons=["dataset_count_more_than_doubled"]),
                ("paused", "refresh_count_anomaly"),
            ),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(expected, refresh.review(diff, 2, 2)[:2])

    def test_explicit_profile_changes_still_require_review(self):
        diff = self.diff(
            changed=[{"dataset_id": IDS[0], "fields": ["resource_context"]}]
        )
        self.assertEqual(("changed", None), refresh.review(diff, 2, 2)[:2])
        self.assertEqual(
            ("paused", "refresh_profiles_changed"),
            refresh.review(diff, 2, 2, explicit_profiles=True)[:2],
        )

    def test_limits_are_bounded_integers(self):
        for value in (0, 20, refresh.MAX_LIMIT):
            self.assertTrue(refresh.valid_limit(value))
        for value in (-1, refresh.MAX_LIMIT + 1, True, 1.0, "20"):
            self.assertFalse(refresh.valid_limit(value))


class RefreshCLITests(unittest.TestCase):
    def run_cli(self, report=None, error=None, arguments=()):
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch(
                "search.operations.config.load_config", return_value=object()
            ),
            patch.object(
                lifecycle,
                "refresh_catalog",
                return_value=report,
                side_effect=error,
            ) as action,
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = cli.main(
                ["--config", "/private/product.json", "refresh-catalog"]
                + list(arguments)
            )
        return code, action, stderr.getvalue()

    def test_exit_codes_show_which_outcomes_need_a_person(self):
        for status, code in (
            ("unchanged", 0),
            ("refreshed", 0),
            ("skipped", 0),
            ("paused", 1),
            ("checkpoint", 2),
        ):
            with self.subTest(status=status):
                self.assertEqual(code, self.run_cli({"status": status})[0])

    def test_options_reach_the_lifecycle_action(self):
        _code, action, _errors = self.run_cli(
            {"status": "unchanged"},
            arguments=[
                "--max-missing",
                "5",
                "--max-changed",
                "50",
                "--inference-policy",
                "allow-outage",
                "--deadline-seconds",
                "39600",
                "--profile-set",
                "/private/profile-set.json",
            ],
        )
        options = action.call_args.kwargs
        self.assertTrue(options["allow_inference_outage"])
        self.assertEqual(39_600, options["deadline_seconds"])
        self.assertEqual(
            (5, 50, 16, 7200, Path("/private/profile-set.json")),
            (
                options["max_missing"],
                options["max_changed"],
                options["max_passes"],
                options["wall_seconds"],
                options["profile_set"],
            ),
        )
        self.assertEqual(
            "teardown_network_shared",
            options["describe"](
                teardown.TeardownError("teardown_network_shared")
            ),
        )
        self.assertIsNone(options["describe"](StepFailure("private")))
        _code, action, _errors = self.run_cli({"status": "unchanged"})
        self.assertFalse(action.call_args.kwargs["allow_inference_outage"])
        self.assertIsNone(action.call_args.kwargs["deadline_seconds"])
        self.assertEqual(
            (None, None),
            (
                action.call_args.kwargs["max_missing"],
                action.call_args.kwargs["max_changed"],
            ),
        )

    def test_a_failed_step_reports_its_fixed_code(self):
        code, _action, errors = self.run_cli(
            error=ProductLifecycleError("product_refresh_limits_invalid")
        )
        self.assertEqual(1, code)
        self.assertEqual(
            "product_refresh_limits_invalid", json.loads(errors)["error_code"]
        )

    def test_source_failure_prints_the_same_sanitized_diagnostic(self):
        fixture = "https://example.test/sensitive"
        for source_code, expected in (
            ("source_count_changed", "source_count_changed"),
            (fixture, "source_invalid"),
        ):
            with self.subTest(expected=expected):
                error = source.MetadataSourceError(fixture, code=source_code)
                status, _action, errors = self.run_cli(error=error)
                report = json.loads(errors)
                self.assertEqual(1, status)
                self.assertEqual(expected, report["error_code"])
                self.assertEqual(
                    sync.FAILURE_DESCRIPTIONS[expected],
                    report["error_description"],
                )
                self.assertNotIn(fixture, errors)

    def test_invalid_limits_fail_before_the_lock(self):
        for options in ({"max_missing": -1}, {"max_changed": True}):
            with self.subTest(options=options):
                with self.assertRaises(ProductLifecycleError) as caught:
                    lifecycle.refresh_catalog(object(), **options)
                self.assertEqual(
                    ("product_refresh_limits_invalid",),
                    caught.exception.args,
                )

    def test_invalid_deadline_fails_before_the_lock(self):
        for seconds in (0, -1, True, 1.5):
            with self.subTest(seconds=seconds):
                with self.assertRaisesRegex(
                    ProductLifecycleError, "^product_refresh_deadline_invalid$"
                ):
                    lifecycle.refresh_catalog(
                        object(), deadline_seconds=seconds
                    )

    def test_timer_example_runs_the_refresh_once_a_day(self):
        root = Path(__file__).resolve().parents[3] / "deploy/systemd"
        service = (
            root / "depositarai-catalog-refresh.service.example"
        ).read_text(encoding="utf-8")
        timer = (root / "depositarai-catalog-refresh.timer.example").read_text(
            encoding="utf-8"
        )
        command = next(
            line.removeprefix("ExecStart=").split()
            for line in service.splitlines()
            if line.startswith("ExecStart=")
        )
        self.assertEqual(["-I", "-S", "-B"], command[1:4])
        self.assertTrue(command[4].endswith("scripts/depositarai.py"))
        options = cli.parser().parse_args(command[5:])
        self.assertEqual("refresh-catalog", options.command)
        self.assertEqual("shared-only", options.inference_policy)
        self.assertIn("--inference-policy", command)
        self.assertEqual(39_600, options.deadline_seconds)
        self.assertIn("TimeoutStartSec=12h", service)
        self.assertIn("Nice=19", service)
        self.assertIn("CPUQuota=400%", service)
        self.assertEqual(
            (refresh.DEFAULT_MAX_MISSING, refresh.DEFAULT_MAX_CHANGED),
            (options.max_missing, options.max_changed),
        )
        # The documented delay adds the interval and the random delay; a
        # missed run must not start an outage at boot.
        self.assertIn("OnCalendar=*-*-* 04:00:00 Asia/Taipei", timer)
        self.assertIn("RandomizedDelaySec=15min", timer)
        self.assertIn("Persistent=false", timer)
        self.assertIn("Restart=no", service)

    def test_runbook_scopes_failure_guidance_to_the_cutover_policy(self):
        root = Path(__file__).resolve().parents[3]
        guide = (root / "docs/development/DATA_FRESHNESS.md").read_text(
            encoding="utf-8"
        )
        safety = guide.split("### 安全規則\n", 1)[1].split("\n### ", 1)[0]
        bullets = safety.split("\n- ")
        shared = next(
            (item for item in bullets if "`shared-only`" in item), ""
        )
        outage = next(
            (item for item in bullets if "`allow-outage`" in item), ""
        )
        self.assertIn("`switch-gateway`", shared)
        self.assertIn("`stop-release`", shared)
        self.assertIn(f"`{refresh.OUTAGE[0]}`", outage)
        self.assertLess(
            outage.index("`stop-gateway`"), outage.index("`stop-release`")
        )


if __name__ == "__main__":
    unittest.main()
