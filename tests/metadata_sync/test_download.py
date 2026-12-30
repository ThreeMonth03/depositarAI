"""Production metadata cache tests: real bundles, fake transport, no
services."""

from __future__ import annotations

import json
from dataclasses import replace
from http.client import IncompleteRead
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from depositarai.catalog.build import snapshot as snapshots
from depositarai.operations.metadata_sync import (
    ckan,
    download,
)
from depositarai.operations.metadata_sync import sync as syncer
from depositarai.operations.metadata_sync.errors import MetadataSourceError
from depositarai.operations.metadata_sync.options import SyncPolicy
from depositarai.operations.metadata_sync.scan_pair import Reconciliation
from depositarai.site import SITE
from tests.metadata_sync.fixtures import keyset_page
from tests.metadata_sync.sync_fixture import SyncFixture, dataset


class DownloadTests(SyncFixture):
    def test_only_the_accepted_scans_supply_field_losses(self):
        site = replace(SITE, fields={"title": "translated.en"})
        first = dataset(title="河川")
        final = dataset(title="河川", translated={"en": "Rivers"})
        skipped = dataset(2, tags="invalid")
        scans = iter([first, final, final, final])
        reconciliation = Reconciliation()

        def fetch(after, size, deadline):
            if after is None:
                self.rows = [next(scans), skipped]
            return keyset_page(self.rows, after, size)

        with patch.object(ckan, "SITE", site), patch("time.sleep"):
            report = syncer.sync(
                self.cache,
                fetch=fetch,
                settings=SyncPolicy(retry_source=True),
                reconciliation=reconciliation,
            )
        self.assertEqual(1, report["retry_count"])
        self.assertEqual(1, report["document_count"])
        self.assertEqual({}, reconciliation.losses)
        self.assertEqual({skipped["id"]}, reconciliation.skipped)

    def test_failed_download_keeps_previous_pointer_and_failure_record(
        self,
    ):
        self.sync()
        previous = self.pointer().read_bytes()
        with self.assertRaises(OSError):
            syncer.sync(
                self.cache,
                fetch=lambda *args: (_ for _ in ()).throw(
                    OSError("remote-sensitive-text")
                ),
            )
        self.assertEqual(previous, self.pointer().read_bytes())
        failure = next((self.cache / "runs").glob("*/failure.json"))
        self.assertNotIn("remote-sensitive-text", failure.read_text())
        self.assertEqual(
            "quarantined", json.loads(failure.read_text())["status"]
        )

    def test_unstable_download_never_changes_latest(self):
        self.sync()
        previous = self.pointer().read_bytes()
        count = 0

        def unstable(after_id, rows, _deadline):
            nonlocal count
            count += 1
            return keyset_page([dataset(title=str(count))], after_id, rows)

        with self.assertRaises(MetadataSourceError):
            syncer.sync(self.cache, fetch=unstable)
        self.assertEqual(previous, self.pointer().read_bytes())

    def test_missing_terminal_page_is_retried_without_publishing(self):
        self.sync()
        previous = self.pointer().read_bytes()
        fetches = []

        def fetch(after_id, _rows, _deadline):
            fetches.append(after_id)
            return {
                "count": 2 if after_id is None else 1,
                "results": self.rows[:1] if after_id is None else [],
            }

        with (
            patch.object(syncer.time, "sleep") as sleep,
            self.assertRaises(MetadataSourceError) as caught,
        ):
            syncer.sync(
                self.cache, fetch=fetch, settings=SyncPolicy(retry_source=True)
            )
        self.assertEqual("source_page_missing", caught.exception.code)
        self.assertEqual([None, self.rows[0]["id"]] * 3, fetches)
        self.assertEqual(2, sleep.call_count)
        self.assertEqual(previous, self.pointer().read_bytes())
        failure = next((self.cache / "runs").glob("*/failure.json"))
        receipt = json.loads(failure.read_bytes())
        self.assertEqual("source_page_missing", receipt["failure_code"])
        self.assertNotIn("source_count_checks", receipt)

    def test_second_scan_timeout_keeps_first_scan_count_check(self):
        self.sync()
        previous = self.pointer().read_bytes()
        scans = 0

        def fetch(after_id, rows, deadline):
            nonlocal scans
            if after_id is None:
                scans += 1
                if scans == 2:
                    raise TimeoutError("synthetic read timeout")
            return self.fetch(after_id, rows, deadline)

        with (
            patch.object(syncer.time, "monotonic", return_value=1000.0),
            patch.object(download.random, "uniform", return_value=0.75),
            self.assertRaises(MetadataSourceError) as caught,
        ):
            syncer.sync(
                self.cache,
                fetch=fetch,
                settings=SyncPolicy(retry_source=True, outer_deadline=1000.5),
            )
        self.assertEqual("timeout", caught.exception.code)
        self.assertEqual(previous, self.pointer().read_bytes())
        failure = next((self.cache / "runs").glob("*/failure.json"))
        receipt = json.loads(failure.read_bytes())
        self.assertEqual(
            [
                {
                    "scanned_count": 2,
                    "min_delta": 0,
                    "max_delta": 0,
                    "tolerance": 5,
                }
            ],
            receipt["source_count_checks"],
        )

    def test_a_receipt_forgets_a_record_that_is_no_longer_public(self):
        refused = [dataset(number, language=5) for number in (3, 4)]
        private = dataset(4, private=True)
        # It can happen in the second scan, or in the first of a new attempt.
        downloads = (
            [[*self.rows, *refused], [*self.rows, private]],
            [[*self.rows, *refused], self.rows, [*self.rows, private]],
        )
        for number, scans in enumerate(downloads, 1):
            remaining = iter(scans)
            rows = []

            def fetch(after_id, count, deadline):
                if after_id is None:
                    rows[:] = next(remaining)
                return keyset_page(rows, after_id, count)

            with (
                self.subTest(scans=len(scans)),
                patch.object(syncer.time, "sleep"),
                self.assertRaises(MetadataSourceError),
            ):
                syncer.sync(
                    self.cache,
                    fetch=fetch,
                    settings=SyncPolicy(retry_source=True),
                )
            receipts = list((self.cache / "runs").glob("*/failure.json"))
            self.assertEqual(number, len(receipts))
            text = max(receipts, key=lambda path: path.stat().st_mtime_ns)
            check = json.loads(text.read_bytes())["source_count_checks"][0]
            self.assertEqual(2, check["refused_records"])
            self.assertEqual([refused[0]["id"]], check["refused_record_ids"])

    def test_alternating_counts_are_written_to_the_result_receipt(self):
        def fetch(after_id, rows, deadline):
            page = self.fetch(after_id, rows, deadline)
            if page["results"]:
                page["count"] += len(self.calls) % 2
            return page

        report = syncer.sync(
            self.cache, fetch=fetch, settings=SyncPolicy(retry_source=True)
        )
        checks = [
            {
                "scanned_count": 2,
                "min_delta": 0,
                "max_delta": 1,
                "tolerance": 5,
            }
        ] * 2
        self.assertEqual(0, report["retry_count"])
        self.assertEqual(
            checks,
            json.loads(Path(report["receipt_path"]).read_bytes())[
                "source_count_checks"
            ],
        )

    def test_excessive_count_difference_quarantines_without_publication(self):
        self.sync()
        previous = self.pointer().read_bytes()

        def fetch(after_id, rows, deadline):
            page = self.fetch(after_id, rows, deadline)
            if after_id is None:
                page["count"] += 6
            return page

        with (
            patch.object(syncer.time, "sleep") as sleep,
            self.assertRaises(MetadataSourceError) as caught,
        ):
            syncer.sync(
                self.cache, fetch=fetch, settings=SyncPolicy(retry_source=True)
            )
        self.assertEqual("source_count_changed", caught.exception.code)
        self.assertEqual(2, sleep.call_count)
        failure = next((self.cache / "runs").glob("*/failure.json"))
        receipt = json.loads(failure.read_bytes())
        self.assertEqual("source_count_changed", receipt["failure_code"])
        self.assertEqual(2, receipt["retry_count"])
        self.assertEqual(
            [
                {
                    "scanned_count": 2,
                    "min_delta": 0,
                    "max_delta": 6,
                    "tolerance": 5,
                }
            ]
            * 2,
            receipt["source_count_checks"],
        )
        self.assertEqual(previous, self.pointer().read_bytes())

    def test_spaced_retries_wait_for_two_matching_scans(self):
        now = 1000.0
        changed = [dataset(1, metadata_modified="2026-12-16"), self.rows[1]]
        scans = iter(
            [
                self.rows,
                self.rows[:1],
                self.rows,
                changed,
                self.rows,
                self.rows,
            ]
        )
        records = []

        def fetch(after_id, rows, deadline):
            nonlocal now, records
            self.assertFalse(self.pointer().exists())
            self.assertEqual(2500.0, deadline)
            if after_id is None:
                records = next(scans)
            now += 81.25
            return keyset_page(records, after_id, rows)

        def wait(seconds):
            nonlocal now
            now += seconds

        with (
            patch.object(syncer.time, "monotonic", side_effect=lambda: now),
            patch.object(syncer.time, "sleep", side_effect=wait) as sleep,
            patch.object(
                download.random, "uniform", side_effect=lambda low, high: high
            ) as jitter,
        ):
            report = syncer.sync(
                self.cache,
                fetch=fetch,
                settings=SyncPolicy(retry_source=True, outer_deadline=2500.0),
            )

        self.assertEqual(
            [(120, 150), (240, 270)],
            [call.args for call in jitter.call_args_list],
        )
        self.assertEqual(
            [(150,), (270,)], [call.args for call in sleep.call_args_list]
        )
        self.assertEqual(1395.0, report["elapsed_seconds"])
        self.assertEqual(
            ["source_count_changed", "source_content_changed"],
            [retry["error_code"] for retry in report["retry_reasons"]],
        )
        self.assertEqual(
            self.rows, snapshots.load_source(report["snapshot_path"])
        )
        self.assertTrue(self.pointer().is_file())

    def test_connection_and_server_errors_retry_the_whole_pair(self):
        for error, code in (
            (IncompleteRead(b"part"), "source_connection_failed"),
            (
                HTTPError("https://example.test", 500, "", {}, None),
                "source_http_5xx",
            ),
            (
                HTTPError("https://example.test", 599, "", {}, None),
                "source_http_5xx",
            ),
        ):
            page = keyset_page(self.rows, None, 500)
            empty = {"count": 0, "results": []}
            responses = iter([error, page, empty, page, empty])

            def fetch(*_args):
                response = next(responses)
                if isinstance(response, Exception):
                    raise response
                return response

            with patch("time.sleep"):
                report = syncer.sync(
                    self.cache,
                    fetch=fetch,
                    settings=SyncPolicy(retry_source=True),
                )
            [retry] = report["retry_reasons"]
            self.assertEqual(code, retry["error_code"])

    def test_three_timeouts_leave_the_last_good_catalog_in_place(self):
        self.sync()
        previous = self.pointer().read_bytes()
        attempts = []

        def unavailable(*_args):
            attempts.append(None)
            raise TimeoutError

        with (
            patch.object(syncer.time, "sleep"),
            self.assertRaises(download.MetadataDownloadError) as caught,
        ):
            syncer.sync(
                self.cache,
                fetch=unavailable,
                settings=SyncPolicy(retry_source=True),
            )
        self.assertEqual("timeout", caught.exception.code)
        self.assertEqual(3, len(attempts))
        self.assertEqual(previous, self.pointer().read_bytes())

    def test_retry_must_leave_a_full_pair_even_after_sleep(self):
        attempt = download.Download(445, retry=True)
        for ticks, sleeps in (([0], 0), ([0, 121], 1)):
            with (
                patch.object(download.time, "monotonic", side_effect=ticks),
                patch.object(download.random, "uniform", return_value=120),
                patch.object(download.time, "sleep") as sleep,
            ):
                attempt.deadline = 445 + sleeps
                self.assertFalse(
                    attempt._wait_to_retry("source_count_changed")
                )
            self.assertEqual(sleeps, sleep.call_count)

    def test_consistency_retry_requires_time_for_a_full_pair(self):
        now = 1000.0
        scans = iter([self.rows, self.rows[:1]])
        records = []

        def fetch(after_id, rows, deadline):
            nonlocal now, records
            self.assertEqual(1500.0, deadline)
            if after_id is None:
                records = next(scans)
            now += 81.25
            return keyset_page(records, after_id, rows)

        with (
            patch.object(syncer.time, "monotonic", side_effect=lambda: now),
            patch.object(syncer.time, "sleep") as sleep,
            patch.object(download.random, "uniform", return_value=120),
            self.assertRaises(download.MetadataDownloadError) as caught,
        ):
            syncer.sync(
                self.cache,
                fetch=fetch,
                settings=SyncPolicy(retry_source=True, outer_deadline=1500.0),
            )

        self.assertEqual("source_count_changed", caught.exception.code)
        self.assertFalse(self.pointer().exists())
        sleep.assert_not_called()

    def test_insert_or_delete_before_the_cursor_restarts_both_scans(self):
        initial = [dataset(i) for i in range(2, 503)]
        for changed in ([dataset(), *initial], initial[1:]):
            with self.subTest(dataset_count=len(changed)):
                calls = []

                def fetch(after_id, rows, _deadline):
                    records = changed if calls else initial
                    calls.append(after_id)
                    return keyset_page(records, after_id, rows)

                with patch.object(syncer.time, "sleep") as sleep:
                    report = syncer.sync(
                        self.cache,
                        fetch=fetch,
                        settings=SyncPolicy(retry_source=True),
                    )
                self.assertEqual(initial[499]["id"], calls[1])
                self.assertEqual(4, calls.count(None))
                self.assertEqual(1, report["retry_count"])
                sleep.assert_called_once()
                rows = snapshots.load_source(report["snapshot_path"])
                self.assertEqual(
                    [item["id"] for item in changed],
                    [item["id"] for item in rows],
                )

    def test_nonempty_page_cannot_report_fewer_matches_than_results(self):
        self.sync()
        previous = self.pointer().read_bytes()
        pages = iter(
            [{"count": 0, "results": [dataset()]}, {"count": 0, "results": []}]
            * 2
        )
        try:
            with self.assertRaises(MetadataSourceError) as caught:
                syncer.sync(self.cache, fetch=lambda *_: next(pages))
            self.assertEqual("source_incomplete", caught.exception.code)
        finally:
            self.assertEqual(previous, self.pointer().read_bytes())

    def test_source_failures_have_closed_codes_and_never_replace_latest(self):
        self.sync()
        previous = self.pointer().read_bytes()
        page = {"count": 1, "results": [dataset()]}
        empty = {"count": 0, "results": []}
        complete = [page, empty]
        for pages, code in (
            ([TimeoutError("secret-url")], "timeout"),
            ([page, TimeoutError("secret-body")], "timeout"),
            ([URLError(TimeoutError("secret-timeout"))], "timeout"),
            ([OSError("secret-url")], "io_failure"),
            ([empty], "source_incomplete"),
            ([page, {"count": -1, "results": []}], "source_incomplete"),
            ([page, page], "source_id_order"),
            (
                [{"count": 1, "results": [dataset(private=True)]}],
                "source_record_invalid",
            ),
            (
                [*complete, {"count": 2, "results": self.rows}, empty],
                "source_count_changed",
            ),
            (
                [
                    *complete,
                    {"count": 1, "results": [dataset(title="changed")]},
                    empty,
                ],
                "source_content_changed",
            ),
            (
                [
                    *complete,
                    {"count": 1, "results": [dataset(unindexed="new")]},
                    empty,
                ],
                "source_content_changed",
            ),
        ):
            with self.subTest(code=code):
                before = set((self.cache / "runs").glob("*/failure.json"))
                pages = iter(pages)

                def fetch(*_args):
                    result = next(pages)
                    if isinstance(result, Exception):
                        raise result
                    return result

                with self.assertRaises(
                    ValueError if code.startswith("source_") else OSError
                ):
                    syncer.sync(self.cache, fetch=fetch)
                failures = (
                    set((self.cache / "runs").glob("*/failure.json")) - before
                )
                failure = failures.pop().read_bytes()
                self.assertEqual(code, json.loads(failure)["failure_code"])
                self.assertNotIn(b"secret-", failure)
                self.assertEqual(previous, self.pointer().read_bytes())

    def test_unknown_exception_names_and_messages_are_not_receipt_fields(self):
        self.sync()
        previous = self.pointer().read_bytes()
        secret_type = type("PRIVATE_CLASS_SENTINEL", (RuntimeError,), {})

        def fetch(*_args):
            raise secret_type("https://example.test/PRIVATE_URL_SENTINEL")

        with self.assertRaises(secret_type):
            syncer.sync(self.cache, fetch=fetch)
        failure = next(
            (self.cache / "runs").glob("*/failure.json")
        ).read_bytes()
        self.assertNotIn(b"PRIVATE_", failure)
        self.assertEqual("Exception", json.loads(failure)["error_type"])
        self.assertEqual(
            "unexpected_failure", json.loads(failure)["failure_code"]
        )
        self.assertEqual(previous, self.pointer().read_bytes())
