"""Replay a sanitized recording of CKAN search and direct record lookup."""

import json
import unittest
from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from depositarai.catalog.build import policy, snapshot
from depositarai.operations.metadata_sync import (
    download,
    scan,
    sync,
    transport,
)
from depositarai.operations.metadata_sync.errors import MetadataSourceError
from depositarai.operations.metadata_sync.options import SyncPolicy
from depositarai.serialization import compact_json
from tests.metadata_sync.fixtures import dataset, keyset_page, wire


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="depositar-reconciliation-")
        self.addCleanup(temporary.cleanup)
        self.cache = Path(temporary.name)
        self.latest = self.cache / "latest.json"
        fixture = Path(__file__).with_name("reconciliation.json")
        captured = json.loads(fixture.read_bytes())
        self.first, self.common, self.last = captured["search"]
        self.first_id = self.first["id"]
        self.last_id = self.last["id"]
        self.show = captured["show"]

    def replay(
        self, scans, shows, *, count_delta=0, outer_deadline=None, retry=False
    ):
        self.now = 0.0
        self.lookups = []
        self.request_times = []
        pages = deque(
            (cursor, keyset_page(rows, cursor, scan.PAGE_ROWS))
            for rows in scans
            for cursor in (None, rows[-1]["id"])
        )

        def read(request, deadline):
            started = self.now
            self.request_times.append(started)
            self.now += 0.0625
            expected_deadline = started + 60
            if outer_deadline is not None:
                expected_deadline = min(expected_deadline, outer_deadline)
            self.assertEqual(expected_deadline, deadline)
            url = urlsplit(request.full_url)
            params = parse_qs(url.query)
            if url.path.endswith("/package_show"):
                self.assertTrue(not pages or pages[0][0] is None)
                self.assertEqual("data.depositar.io", url.netloc)
                self.assertNotIn("Authorization", dict(request.header_items()))
                identifier = params["id"][0]
                self.lookups.append(identifier)
                value = shows[identifier]
                if isinstance(value, Exception):
                    raise value
                return wire(value)
            cursor, page = pages.popleft()
            if cursor is not None:
                self.assertEqual([f"id:{{{cursor} TO *]"], params["fq"])
            elif count_delta:
                page["count"] += count_delta
            return wire(page)

        def sleep(delay):
            self.now += delay

        with (
            patch.object(transport, "read_page", side_effect=read),
            patch.object(
                transport.time, "monotonic", side_effect=lambda: self.now
            ),
            patch.object(transport.time, "sleep", side_effect=sleep),
            patch.object(
                download.random,
                "uniform",
                side_effect=lambda low, high: (low + high) / 2,
            ),
        ):
            return sync.sync(
                self.cache,
                settings=SyncPolicy(
                    outer_deadline=outer_deadline, retry_source=retry
                ),
            )

    def assert_refused(self, scans, shows, code, **options):
        self.replay([[self.common]] * 2, {})
        previous = self.latest.read_bytes()
        previous_snapshots = set((self.cache / "snapshots").iterdir())
        with self.assertRaises(MetadataSourceError) as caught:
            self.replay(scans, shows, **options)
        self.assertEqual(code, caught.exception.code)
        self.assertEqual(previous, self.latest.read_bytes())
        self.assertEqual(
            previous_snapshots, set((self.cache / "snapshots").iterdir())
        )
        self.assertFalse(list(self.cache.glob("runs/*/reconciliation.json")))

    def test_membership_only_miss_publishes_confirmed_union(self):
        report = self.replay(
            [[self.common], [self.first, self.common]],
            {self.first_id: self.show},
        )
        self.assertEqual(
            "two_reconciled_full_scans", report["source_consistency"]
        )
        self.assertEqual(1, report["source_count_checks"][1]["reconciled_ids"])
        self.assertEqual(2, report["document_count"])
        self.assertEqual(
            [self.first, self.common],
            snapshot.load_source(report["snapshot_path"]),
        )
        self.assertEqual([self.first_id], self.lookups)
        self.assertEqual(
            [0, 10.0625, 20.125, 30.1875, 40.25], self.request_times
        )
        self.assertEqual(
            report["run_id"], json.loads(self.latest.read_bytes())["run_id"]
        )
        private = Path(report["receipt_path"]).with_name("reconciliation.json")
        self.assertEqual(0o600, private.stat().st_mode & 0o777)
        self.assertEqual(
            {"ids": [self.first_id]}, json.loads(private.read_bytes())
        )
        self.assertNotIn(
            self.first_id, json.dumps(report["source_count_checks"])
        )
        cached = sync.sync(self.cache, settings=SyncPolicy(ttl_seconds=60))
        self.assertTrue(cached["cache_hit"])
        self.assertEqual(
            report["source_consistency"], cached["source_consistency"]
        )

    def test_same_count_with_two_confirmed_ids_publishes_union(self):
        last_show = {
            key: val
            for key, val in self.last.items()
            if key != "tracking_summary"
        }
        report = self.replay(
            [[self.common, self.last], [self.first, self.common]],
            {self.first_id: self.show, self.last_id: last_show},
        )
        self.assertEqual(2, report["source_count_checks"][1]["reconciled_ids"])
        self.assertEqual([self.first_id, self.last_id], self.lookups)
        self.assertEqual(50.3125, self.request_times[-1])
        self.assertEqual(
            [self.first, self.common, self.last],
            snapshot.load_source(report["snapshot_path"]),
        )

    def test_missing_or_nonpublic_disputed_record_fails_closed(self):
        unavailable = [
            MetadataSourceError("not found", code="source_http_status"),
            {**self.show, "state": "deleted"},
            {**self.show, "private": True},
            {**self.show, "type": "harvest"},
        ]
        for show in unavailable:
            with self.subTest(show=show):
                self.assert_refused(
                    [[self.first, self.common], [self.common]],
                    {self.first_id: show},
                    "source_count_changed",
                )
                self.assertEqual([self.first_id], self.lookups)

    def test_changed_disputed_content_fails_closed(self):
        different_hash = {**self.show["resources"][0], "hash": "changed"}
        for change in ({"title": "Changed"}, {"resources": [different_hash]}):
            with self.subTest(change=change):
                self.assert_refused(
                    [[self.first, self.common], [self.common, self.last]],
                    {self.first_id: {**self.show, **change}},
                    "source_content_changed",
                )
                self.assertEqual([self.first_id], self.lookups)

    def test_disputed_record_must_agree_on_doi(self):
        old = {**self.first, "doi": "10.1234/old"}
        self.assert_refused(
            [[self.common], [old, self.common]],
            {self.first_id: {**self.show, "doi": "10.1234/new"}},
            "source_content_changed",
        )

    def test_disputed_record_must_agree_on_commercial_use(self):
        self.assert_refused(
            [[self.first, self.common], [self.common]],
            {self.first_id: {**self.show, "isopen": True}},
            "source_content_changed",
        )

    def test_disputed_record_must_agree_on_usable_labels(self):
        self.first["license_id"] = "cc-by"
        self.assert_refused(
            [[self.first, self.common], [self.common]],
            {self.first_id: {**self.show, "license_id": "cc-\u200bby"}},
            "source_content_changed",
        )

    def test_confirming_first_id_cannot_publish_after_second_fails(self):
        self.assert_refused(
            [[self.first, self.common, self.last], [self.common]],
            {
                self.first_id: self.show,
                self.last_id: {**self.last, "private": True},
            },
            "source_count_changed",
        )
        self.assertEqual([self.first_id, self.last_id], self.lookups)

    def test_union_can_fill_all_three_limits(self):
        rows = [dataset(n) for n in range(1, 12)]
        shows = {row["id"]: row for row in rows[1:]}
        size = sum(len(compact_json(row)) + 1 for row in rows)
        with (
            patch.object(policy, "MAX_ROWS", len(rows)),
            patch.object(policy, "MAX_EXPANDED_BYTES", size),
        ):
            report = self.replay([rows, rows[:1]], shows)
        self.assertEqual(len(rows), report["document_count"])
        self.assertEqual(sorted(shows), self.lookups)

    def test_one_changed_common_record_prevents_reconciliation(self):
        altered = {**self.first, "title": "Corrected"}
        self.assert_refused(
            [[self.first, self.common, self.last], [altered, self.common]],
            {self.last_id: self.last},
            "source_content_changed",
        )
        self.assertFalse(self.lookups)

    def test_more_than_ten_disputed_ids_does_not_probe(self):
        extras = [dataset(number) for number in range(4, 15)]
        self.assert_refused(
            [[self.common, *extras], [self.common]], {}, "source_count_changed"
        )
        self.assertFalse(self.lookups)

    def test_change_on_common_id_does_not_probe(self):
        changed = {**self.common, "tracking_summary": {"total": 1}}
        self.assert_refused(
            [[self.first, self.common], [changed]],
            {},
            "source_content_changed",
        )
        self.assertFalse(self.lookups)

    def test_count_tolerance_failure_does_not_probe(self):
        self.assert_refused(
            [[self.first, self.common], [self.common]],
            {},
            "source_count_changed",
            count_delta=6,
        )
        self.assertFalse(self.lookups)

    def test_lookup_shares_download_deadline(self):
        self.assert_refused(
            [[self.first, self.common], [self.common]],
            {},
            "source_count_changed",
            outer_deadline=40.25,
        )
        self.assertFalse(self.lookups)

    def test_a_matching_retry_cannot_restore_an_unconfirmed_record(self):
        stale, public = [self.first, self.common], [self.common]
        report = self.replay(
            [stale, public, stale, stale, public, public],
            {self.first_id: {**self.show, "state": "deleted"}},
            retry=True,
        )
        self.assertEqual([self.first_id], self.lookups)
        self.assertEqual(
            ["source_count_changed", "source_content_changed"],
            [reason["error_code"] for reason in report["retry_reasons"]],
        )
        self.assertEqual(public, snapshot.load_source(report["snapshot_path"]))
