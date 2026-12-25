"""Production metadata cache tests: real bundles, fake transport, no
services."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from depositarai.catalog.build import builder
from depositarai.operations.metadata_sync import (
    ckan,
    evidence,
    storage,
)
from depositarai.operations.metadata_sync import sync as syncer
from depositarai.operations.metadata_sync.options import SyncPolicy
from depositarai.serialization import compact_json
from tests.metadata_sync.sync_fixture import SyncFixture


class EvidenceTests(SyncFixture):
    def test_origin_receipt_is_checked_even_for_the_current_run(self):
        first = self.sync()
        with (
            patch.object(
                evidence, "_read_receipt", wraps=evidence._read_receipt
            ) as read,
            patch.object(
                evidence, "_source_receipt", wraps=evidence._source_receipt
            ) as check,
        ):
            self.sync(settings=SyncPolicy(ttl_seconds=60))
        read.assert_called_once()
        self.assertEqual(check.call_count, 2)
        current, origin = check.call_args_list
        self.assertIs(current.args[0], origin.args[0])
        self.assertEqual(origin.args[3:5], (first["run_id"], 2))

    def test_online_observation_precedes_build_and_survives_two_ttl_hits(self):
        clock = [1000]
        build = builder.build_bundle

        def fetch(*args):
            clock[0] += 1
            return self.fetch(*args)

        def build_later(*args, **kwargs):
            clock[0] += 5
            return build(*args, **kwargs)

        with (
            patch.object(syncer.time, "time", side_effect=lambda: clock[0]),
            patch.object(builder, "build_bundle", side_effect=build_later),
        ):
            first = syncer.sync(self.cache, fetch=fetch)
        observation = first["source_observation"]
        self.assertEqual(
            {
                "schema_version": 1,
                "kind": "complete_online",
                "clock": "operator_utc",
                "started_at": 1000,
                "completed_at": 1004,
                "source_endpoint": ckan.ENDPOINT,
                "snapshot_sha256": first["snapshot_sha256"],
                "evidence_run_id": first["run_id"],
            },
            observation,
        )
        self.assertEqual(1009, first["fetched_at"])
        self.assertEqual(1009, first["decision_at"])
        self.assertIsNone(first["cache_used_at"])
        original = Path(first["receipt_path"]).read_bytes()
        for instant in (1010, 1020):
            with patch.object(syncer.time, "time", return_value=instant):
                reused = self.sync(settings=SyncPolicy(ttl_seconds=60))
            self.assertTrue(reused["cache_hit"])
            self.assertNotEqual(first["run_id"], reused["run_id"])
            self.assertEqual(observation, reused["source_observation"])
            self.assertEqual(instant, reused["decision_at"])
            self.assertEqual(instant, reused["cache_used_at"])
            self.assertEqual(1009, reused["fetched_at"])
        self.assertEqual(original, Path(first["receipt_path"]).read_bytes())
        self.assertEqual(4, len(self.calls))

    def test_offline_observation_stays_unknown_when_reused(self):
        snapshot = self.root / "offline.jsonl"
        snapshot.write_bytes(
            b"".join(compact_json(r) + b"\n" for r in self.rows)
        )
        with patch.object(syncer.time, "time", return_value=1000):
            first = syncer.sync(self.cache, snapshot=snapshot)
        original = Path(first["receipt_path"]).read_bytes()
        with patch.object(syncer.time, "time", return_value=1010):
            reused = self.sync(settings=SyncPolicy(ttl_seconds=60))
        observation = reused["source_observation"]
        self.assertEqual("unknown_offline", observation["kind"])
        self.assertIsNone(observation["started_at"])
        self.assertIsNone(observation["completed_at"])
        self.assertEqual(first["source_observation"], observation)
        self.assertEqual(1010, reused["cache_used_at"])
        self.assertEqual([], self.calls)
        self.assertEqual(original, Path(first["receipt_path"]).read_bytes())

    def test_old_immutable_receipt_has_unknown_observation_without_today_fill(
        self,
    ):
        with patch.object(syncer.time, "time", return_value=1000):
            self.sync()
            first = self.sync(settings=SyncPolicy(ttl_seconds=60))
        self.assertTrue(first["cache_hit"])
        receipt_path = Path(first["receipt_path"])
        old = json.loads(receipt_path.read_bytes())
        old["schema_version"] = 1
        for key in ("source_observation", "decision_at", "cache_used_at"):
            del old[key]
        receipt_path.write_bytes(compact_json(old) + b"\n")
        pointer = json.loads(self.pointer().read_bytes())
        pointer["schema_version"] = 1
        del pointer["source_observation"]
        self.pointer().write_bytes(compact_json(pointer) + b"\n")
        immutable = receipt_path.read_bytes()
        for instant in (1010, 1020):
            with patch.object(syncer.time, "time", return_value=instant):
                reused = self.sync(settings=SyncPolicy(ttl_seconds=60))
            observation = reused["source_observation"]
            self.assertEqual("unknown_legacy", observation["kind"])
            self.assertEqual(first["run_id"], observation["evidence_run_id"])
            self.assertIsNone(observation["started_at"])
            self.assertIsNone(observation["completed_at"])
            self.assertEqual(1000, reused["fetched_at"])
            self.assertEqual(2, reused["schema_version"])
            self.assertEqual(immutable, receipt_path.read_bytes())
        self.assertEqual(4, len(self.calls))

    def test_observation_origin_identity_is_revalidated_on_cache_hit(self):
        first = self.sync()
        self.sync(settings=SyncPolicy(ttl_seconds=60))
        origin_path = Path(first["receipt_path"])
        original = origin_path.read_bytes()
        previous = self.pointer().read_bytes()
        for key, value in (
            ("run_id", "a" * 32),
            ("source_endpoint", "https://example.test/secret"),
            ("status", "quarantined"),
            ("schema_version", 1),
            ("source_consistency", "offline_not_checked"),
            ("snapshot_sha256", "a" * 64),
            ("decision_at", first["fetched_at"] + 3600),
            ("cache_hit", True),
            ("cache_used_at", first["fetched_at"]),
        ):
            with self.subTest(field=key):
                changed = json.loads(original)
                changed[key] = value
                origin_path.write_bytes(compact_json(changed) + b"\n")
                with self.assertRaises(evidence.ObservationError):
                    self.sync(settings=SyncPolicy(ttl_seconds=60))
                self.assertEqual(previous, self.pointer().read_bytes())
                origin_path.write_bytes(original)
        self.assertEqual(4, len(self.calls))

    def test_v2_cannot_lose_observation_or_disagree_with_original(self):
        first = self.sync()
        self.sync(settings=SyncPolicy(ttl_seconds=60))
        original_pointer = self.pointer().read_bytes()
        origin_path = Path(first["receipt_path"])
        original_receipt = origin_path.read_bytes()
        pointer = json.loads(original_pointer)
        del pointer["source_observation"]
        self.pointer().write_bytes(compact_json(pointer) + b"\n")
        tampered = self.pointer().read_bytes()
        with self.assertRaises(storage.SyncError):
            self.sync(settings=SyncPolicy(ttl_seconds=60))
        self.assertEqual(tampered, self.pointer().read_bytes())
        self.pointer().write_bytes(original_pointer)
        receipt = json.loads(original_receipt)
        receipt["source_observation"]["started_at"] -= 1
        origin_path.write_bytes(compact_json(receipt) + b"\n")
        with self.assertRaises(evidence.ObservationError):
            self.sync(settings=SyncPolicy(ttl_seconds=60))
        self.assertEqual(original_pointer, self.pointer().read_bytes())
        self.assertEqual(4, len(self.calls))

    def test_origin_observation_is_validated_before_numeric_equality(self):
        with patch.object(syncer.time, "time", return_value=1):
            first = self.sync()
            self.sync(settings=SyncPolicy(ttl_seconds=60))
        previous = self.pointer().read_bytes()
        origin_path = Path(first["receipt_path"])
        original = origin_path.read_bytes()
        for field, value in (
            ("schema_version", True),
            ("started_at", True),
            ("completed_at", 1.0),
        ):
            with self.subTest(field=field):
                changed = json.loads(original)
                changed["source_observation"][field] = value
                origin_path.write_bytes(compact_json(changed) + b"\n")
                with (
                    patch.object(syncer.time, "time", return_value=2),
                    self.assertRaises(evidence.ObservationError),
                ):
                    self.sync(settings=SyncPolicy(ttl_seconds=60))
                self.assertEqual(previous, self.pointer().read_bytes())
        self.assertEqual(4, len(self.calls))

    def test_linked_origin_cache_fields_cannot_claim_a_new_observation(self):
        snapshot = self.root / "original.jsonl"
        snapshot.write_bytes(
            b"".join(compact_json(row) + b"\n" for row in self.rows)
        )
        for kind in ("online", "offline"):
            with self.subTest(kind=kind):
                cache = self.root / kind
                cache.mkdir(mode=0o700)
                options = (
                    {"fetch": self.fetch}
                    if kind == "online"
                    else {"snapshot": snapshot}
                )
                with patch.object(syncer.time, "time", return_value=1000):
                    first = syncer.sync(cache, **options)
                with patch.object(syncer.time, "time", return_value=1010):
                    syncer.sync(
                        cache,
                        fetch=self.fetch,
                        settings=SyncPolicy(ttl_seconds=60),
                    )
                previous = (cache / "latest.json").read_bytes()
                origin_path = Path(first["receipt_path"])
                origin = json.loads(origin_path.read_bytes())
                origin.update(
                    cache_hit=True, cache_used_at=origin["fetched_at"]
                )
                origin_path.write_bytes(compact_json(origin) + b"\n")
                with (
                    patch.object(syncer.time, "time", return_value=1020),
                    self.assertRaisesRegex(
                        evidence.ObservationError, "lineage mismatch"
                    ),
                ):
                    syncer.sync(
                        cache,
                        fetch=self.fetch,
                        settings=SyncPolicy(ttl_seconds=60),
                    )
                self.assertEqual(
                    previous, (cache / "latest.json").read_bytes()
                )
                failure = next((cache / "runs").glob("*/failure.json"))
                self.assertEqual(
                    "evidence_invalid",
                    json.loads(failure.read_bytes())["failure_code"],
                )

    def test_current_cache_fields_cannot_hide_reuse_or_omit_nullable_time(
        self,
    ):
        with patch.object(syncer.time, "time", return_value=1000):
            self.sync()
        with patch.object(syncer.time, "time", return_value=1010):
            current = self.sync(settings=SyncPolicy(ttl_seconds=60))
        previous = self.pointer().read_bytes()
        receipt_path = Path(current["receipt_path"])
        original = receipt_path.read_bytes()
        for missing in (False, True):
            with self.subTest(missing_time=missing):
                changed = json.loads(original)
                if missing:
                    del changed["cache_used_at"]
                else:
                    changed.update(cache_hit=False, cache_used_at=None)
                receipt_path.write_bytes(compact_json(changed) + b"\n")
                with (
                    patch.object(syncer.time, "time", return_value=1020),
                    self.assertRaises(evidence.ObservationError),
                ):
                    self.sync(settings=SyncPolicy(ttl_seconds=60))
                self.assertEqual(previous, self.pointer().read_bytes())
        self.assertEqual(4, len(self.calls))

    def test_clock_failures_preserve_latest_and_have_closed_codes(self):
        self.sync()
        previous = self.pointer().read_bytes()
        for times, code in (
            ([float("nan")], "clock_invalid"),
            ([True], "clock_invalid"),
            ([-1], "clock_invalid"),
            ([1002, 1000], "clock_reversed"),
            ([1000, 1002, 1001], "clock_future"),
            ([1000, 1002, 1003, 1002], "clock_future"),
        ):
            with self.subTest(code=code, times=times):
                before = set((self.cache / "runs").glob("*/failure.json"))
                with (
                    patch.object(syncer.time, "time", side_effect=times),
                    self.assertRaises(ValueError),
                ):
                    self.sync()
                failures = (
                    set((self.cache / "runs").glob("*/failure.json")) - before
                )
                self.assertEqual(1, len(failures))
                failure = json.loads(failures.pop().read_bytes())
                self.assertEqual(code, failure["failure_code"])
                self.assertEqual(previous, self.pointer().read_bytes())

    def test_future_and_invalid_retained_observation_cannot_be_reused(self):
        first = self.sync()
        pointer = json.loads(self.pointer().read_bytes())
        for field, value in (
            ("started_at", first["fetched_at"] + 1),
            ("completed_at", first["fetched_at"] + 1),
            ("kind", []),
            ("schema_version", True),
        ):
            with self.subTest(field=field):
                changed = deepcopy(pointer)
                changed["source_observation"][field] = value
                self.pointer().write_bytes(compact_json(changed) + b"\n")
                previous = self.pointer().read_bytes()
                with self.assertRaises(storage.SyncError):
                    self.sync(settings=SyncPolicy(ttl_seconds=60))
                self.assertEqual(previous, self.pointer().read_bytes())
        self.assertEqual(4, len(self.calls))
