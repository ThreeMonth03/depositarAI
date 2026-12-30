"""Two full scans, direct checks and observation clocks."""

import hashlib
import time
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from depositarai.catalog.build import policy
from depositarai.catalog.build.codec import strict_json
from depositarai.operations.metadata_sync import (
    ckan,
    download,
    scan,
    scan_pair,
)
from depositarai.operations.metadata_sync.errors import MetadataSourceError
from depositarai.serialization import compact_json
from tests.metadata_sync.fixtures import dataset, keyset_page


class StabilityTests(unittest.TestCase):
    def setUp(self):
        self.first = dataset()
        self.page = keyset_page([self.first], None, scan.PAGE_ROWS)
        self.empty = keyset_page([], None, scan.PAGE_ROWS)

    def stable(self, pages):
        pages = iter(pages)
        self.calls = []

        def fetch(after_id, rows, deadline):
            self.calls.append((after_id, rows, deadline))
            page = next(pages)
            if isinstance(page, Exception):
                raise page
            return page

        with patch.object(time, "monotonic", return_value=0):
            return scan_pair.stable_download(10, fetch)

    def test_both_scans_must_refuse_the_same_records(self):
        bad, good = dataset(2, language=5), dataset(2)
        for second in (good, dataset(2, language=5, keywords="a")):
            pages = [
                keyset_page([self.first, bad], None, scan.PAGE_ROWS),
                self.empty,
                keyset_page([self.first, second], None, scan.PAGE_ROWS),
                self.empty,
            ]
            with (
                self.subTest(second=second),
                self.assertRaises(MetadataSourceError) as caught,
            ):
                self.stable(pages)
            self.assertEqual("source_content_changed", caught.exception.code)

    def test_a_failed_second_scan_keeps_the_counts_of_both(self):
        good = [self.first, *map(dataset, range(2, 8))]
        bad = [self.first, *(dataset(n, language=5) for n in range(2, 8))]
        with self.assertRaises(MetadataSourceError) as caught:
            self.stable(
                [
                    keyset_page(good, None, scan.PAGE_ROWS),
                    self.empty,
                    keyset_page(bad, None, scan.PAGE_ROWS),
                    self.empty,
                ]
            )
        self.assertEqual("source_record_invalid", caught.exception.code)
        self.assertEqual(
            [(7, None), (7, 6)],
            [
                (check["scanned_count"], check.get("refused_records"))
                for check in caught.exception.count_checks
            ],
        )

    def test_a_timeout_in_the_second_scan_keeps_what_it_had(self):
        page = keyset_page(
            [self.first, dataset(2, language=5)], None, scan.PAGE_ROWS
        )
        fetch = Mock(side_effect=[page, self.empty, page, TimeoutError()])
        with (
            patch.object(time, "monotonic", return_value=0),
            self.assertRaises(TimeoutError) as caught,
        ):
            scan_pair.stable_download(10, fetch)
        complete, partial = caught.exception.count_checks
        self.assertEqual(
            {**partial, "min_delta": 0, "max_delta": 0, "tolerance": 5},
            complete,
        )
        self.assertEqual([dataset(2)["id"]], partial["refused_record_ids"])

    def test_scan_rejects_changes_in_oversized_record_membership(self):
        large_field = "水" * 100
        first = [self.first, dataset(2, unindexed=large_field)]
        second = [self.first, dataset(3, unindexed=large_field)]
        pages = [
            keyset_page(first, None, scan.PAGE_ROWS),
            self.empty,
            keyset_page(second, None, scan.PAGE_ROWS),
            self.empty,
        ]
        with (
            patch.object(
                policy,
                "MAX_LINE_BYTES",
                len(compact_json(self.first)) + 1,
            ),
            self.assertRaises(MetadataSourceError) as caught,
        ):
            self.stable(pages)
        self.assertEqual("source_content_changed", caught.exception.code)
        self.assertEqual(
            [1, 1],
            [
                row["oversized_records"]
                for row in caught.exception.count_checks
            ],
        )

    def test_every_skipped_record_is_known_afterwards(self):
        rows = [dataset(n, language=5) for n in range(1, 24)]
        rows += [dataset(n) for n in range(24, 1151)]
        reconciliation = scan_pair.Reconciliation()
        records, checks = scan_pair.stable_download(
            time.monotonic() + 600,
            lambda after_id, size, _: keyset_page(rows, after_id, size),
            reconciliation=reconciliation,
        )
        self.assertEqual(rows[23:], records)
        self.assertEqual(
            {row["id"] for row in rows[:23]}, reconciliation.skipped
        )
        self.assertEqual(20, len(checks[-1]["refused_record_ids"]))

    def test_two_complete_scans_accept_alternating_counts(self):
        first = [dataset(index) for index in range(1, 502)]
        second = [dict(item) for item in first]
        cursors = [None, first[499]["id"], first[-1]["id"]]
        pages = []
        for items in (first, second):
            for cursor in cursors:
                page = keyset_page(items, cursor, scan.PAGE_ROWS)
                if page["results"]:
                    page["count"] += len(pages) % 2
                pages.append(page)
        records, checks = self.stable(pages)
        self.assertEqual(501, len(records))
        for expected, actual in zip(first, records):
            self.assertIs(expected, actual)
        self.assertEqual(
            [(cursor, 500, 10) for cursor in cursors] * 2, self.calls
        )
        self.assertEqual(
            [
                {
                    "scanned_count": 501,
                    "min_delta": 0,
                    "max_delta": 1,
                    "tolerance": 5,
                }
            ]
            * 2,
            checks,
        )

    def test_count_tolerance_scales_with_scan_size(self):
        items = [dataset(index) for index in range(1400)]

        def fetch(after_id, rows, _deadline):
            page = keyset_page(items, after_id, rows)
            if page["results"]:
                page["count"] += 7
            return page

        with patch.object(time, "monotonic", return_value=0):
            records, checks = scan_pair.stable_download(10, fetch)
        self.assertEqual(items, records)
        self.assertEqual([7, 7], [check["tolerance"] for check in checks])
        self.assertEqual([7, 7], [check["max_delta"] for check in checks])

    def test_excessive_count_difference_fails_after_two_complete_scans(self):
        page = {**self.page, "count": 7}
        with self.assertRaises(MetadataSourceError) as caught:
            self.stable([page, self.empty] * 2)
        self.assertEqual("source_count_changed", caught.exception.code)
        self.assertEqual(
            [
                {
                    "scanned_count": 1,
                    "min_delta": 0,
                    "max_delta": 6,
                    "tolerance": 5,
                }
            ]
            * 2,
            caught.exception.count_checks,
        )

    def test_changed_unindexed_metadata_rejects_after_both_scans(self):
        changed = {"count": 1, "results": [dataset(unindexed="after")]}
        with self.assertRaises(MetadataSourceError) as caught:
            self.stable([self.page, self.empty, changed, self.empty])
        self.assertEqual("source_content_changed", caught.exception.code)
        self.assertIn("changed between complete scans", str(caught.exception))
        self.assertEqual(
            [(None, 500, 10), (self.first["id"], 500, 10)] * 2, self.calls
        )

    def test_same_count_with_different_ids_rejects_after_both_scans(self):
        replacement = {"count": 1, "results": [dataset(2)]}
        with self.assertRaises(MetadataSourceError) as caught:
            self.stable([self.page, self.empty, replacement, self.empty])
        self.assertEqual("source_content_changed", caught.exception.code)

    def test_transport_error_is_preserved_and_ends_the_scan(self):
        prefixes = ([], [self.page], [self.page, self.empty])
        for error in (OSError("synthetic IO"), TimeoutError("synthetic time")):
            for prefix in prefixes:
                with self.subTest(error=type(error), good_pages=len(prefix)):
                    with self.assertRaises(type(error)) as caught:
                        self.stable([*prefix, error])
                    self.assertIs(error, caught.exception)
                    if len(prefix) == 2:
                        [check] = caught.exception.count_checks
                        self.assertEqual(1, check["scanned_count"])
                    self.assertEqual(len(prefix) + 1, len(self.calls))

    def test_changed_scan_count_and_empty_catalog_have_closed_codes(self):
        with self.assertRaises(MetadataSourceError) as caught:
            self.stable(
                [
                    self.page,
                    self.empty,
                    {"count": 2, "results": [dataset(), dataset(2)]},
                    self.empty,
                ]
            )
        self.assertEqual("source_count_changed", caught.exception.code)
        with self.assertRaises(MetadataSourceError) as caught:
            self.stable([self.empty])
        self.assertEqual("source_incomplete", caught.exception.code)

    def test_production_transport_is_paced_across_both_scans(self):
        now = [0.0]
        started = []

        def fetch(after_id, rows, _deadline):
            started.append(now[0])
            now[0] += 0.0625
            return keyset_page([self.first], after_id, rows)

        def sleep(delay):
            now[0] += delay

        with (
            patch.object(time, "monotonic", side_effect=lambda: now[0]),
            patch.object(time, "sleep", side_effect=sleep),
            patch.object(ckan, "fetch_page", side_effect=fetch) as transport,
        ):
            records, _ = scan_pair.stable_download(40)
        self.assertEqual([self.first], records)
        self.assertEqual([0, 10.0625, 20.125, 30.1875], started)
        self.assertEqual(
            [(None, 500, 40), (self.first["id"], 500, 40)] * 2,
            [call.args for call in transport.call_args_list],
        )

    def test_production_transport_confirms_disputed_membership(self):
        disputed = dataset(2)
        pages = [
            self.page,
            self.empty,
            keyset_page([self.first, disputed], None, scan.PAGE_ROWS),
            self.empty,
        ]
        fetch_package = Mock(return_value=disputed)
        reconciliation = scan_pair.Reconciliation()
        with (
            patch.object(time, "monotonic", return_value=0),
            patch.object(time, "sleep"),
            patch.object(ckan, "fetch_page", side_effect=pages),
            patch.object(ckan, "fetch_package", fetch_package),
        ):
            records, checks = scan_pair.stable_download(
                60, reconciliation=reconciliation
            )

        fetch_package.assert_called_once_with(disputed["id"], 60)
        self.assertEqual([self.first, disputed], records)
        self.assertEqual([disputed["id"]], reconciliation.confirmed)
        self.assertEqual(1, checks[-1]["reconciled_ids"])

    def test_a_failed_lookup_cannot_be_overruled_by_matching_scans(self):
        disputed = dataset(2)
        both = keyset_page([self.first, disputed], None, scan.PAGE_ROWS)
        pages = [self.page, self.empty, both, self.empty]
        pages += [both, self.empty] * 2
        reconciliation = scan_pair.Reconciliation()
        with (
            patch.object(time, "monotonic", return_value=0),
            patch.object(time, "sleep"),
            patch.object(ckan, "fetch_page", side_effect=pages),
            patch.object(ckan, "fetch_package", side_effect=OSError),
        ):
            for _ in range(2):
                with self.assertRaises(MetadataSourceError):
                    scan_pair.stable_download(
                        60, reconciliation=reconciliation
                    )
        self.assertEqual({disputed["id"]}, reconciliation.unconfirmed)

    def test_with_a_filter_a_difference_repeats_the_download(self):
        # The second record can have left the filter since the first scan.
        pages = [
            keyset_page([self.first, dataset(2)], None, scan.PAGE_ROWS),
            self.empty,
            self.page,
            self.empty,
        ]
        fetch_package = Mock(return_value=dataset(2))
        filtered = replace(scan_pair.SITE, filter="organization:parks")
        with (
            patch.object(scan_pair, "SITE", filtered),
            patch.object(time, "monotonic", return_value=0),
            patch.object(time, "sleep"),
            patch.object(ckan, "fetch_page", side_effect=pages),
            patch.object(ckan, "fetch_package", fetch_package),
            self.assertRaises(MetadataSourceError) as caught,
        ):
            scan_pair.stable_download(60)
        self.assertIn(caught.exception.code, download.CONSISTENCY_RETRY_CODES)
        fetch_package.assert_not_called()

    def test_pacing_never_sleeps_or_fetches_past_deadline(self):
        with (
            patch.object(time, "monotonic", return_value=0),
            patch.object(time, "sleep") as sleep,
            patch.object(ckan, "fetch_page", return_value=self.page) as fetch,
            self.assertRaises(MetadataSourceError) as caught,
        ):
            scan_pair.stable_download(10)
        self.assertEqual("timeout", caught.exception.code)
        fetch.assert_called_once_with(None, 500, 10)
        sleep.assert_not_called()

    def test_observation_times_both_scans_without_copying_records(self):
        fetch = Mock(side_effect=[self.page, self.empty] * 2)
        with (
            patch.object(time, "monotonic", return_value=0),
            patch.object(time, "time", side_effect=[1000, 1002]),
        ):
            records, interval, _ = scan_pair.observed_download(10, fetch)
        self.assertIs(self.first, records[0])
        self.assertEqual((1000, 1002), interval)
        self.assertEqual(4, fetch.call_count)

    def test_same_operator_tick_can_cover_both_scans(self):
        with (
            patch.object(time, "monotonic", return_value=0),
            patch.object(time, "time", return_value=0),
        ):
            fetch = Mock(side_effect=[self.page, self.empty] * 2)
            _, interval, _ = scan_pair.observed_download(10, fetch)
        self.assertEqual((0, 0), interval)

    def test_observation_rejects_invalid_and_reversed_operator_clocks(self):
        for value in (True, -1, float("nan"), float("inf"), "1000"):
            with self.subTest(value=value):
                fetch = Mock()
                with (
                    patch.object(time, "time", return_value=value),
                    self.assertRaises(MetadataSourceError) as caught,
                ):
                    scan_pair.observed_download(10, fetch)
                self.assertEqual("clock_invalid", caught.exception.code)
                fetch.assert_not_called()
        with (
            patch.object(time, "time", side_effect=[1002, 1000]),
            patch.object(time, "monotonic", return_value=0),
            self.assertRaises(MetadataSourceError) as caught,
        ):
            scan_pair.observed_download(
                10, Mock(side_effect=[self.page, self.empty] * 2)
            )
        self.assertEqual("clock_reversed", caught.exception.code)

    def observe(self, fetch_times, *, completion_tick=None, second=None):
        now = [0]
        second = self.page if second is None else second
        pages = iter([self.page, self.empty, second, self.empty])
        times = iter(fetch_times)
        operator = iter([1000, 1002])

        def fetch(after_id, rows, deadline):
            now[0] = next(times)
            return next(pages)

        def operator_clock():
            value = next(operator)
            if value == 1002 and completion_tick is not None:
                now[0] = completion_tick
            return value

        with (
            patch.object(time, "monotonic", side_effect=lambda: now[0]),
            patch.object(time, "time", side_effect=operator_clock),
        ):
            return scan_pair.observed_download(11, fetch)

    def test_in_time_repeat_scans_and_completion_succeed(self):
        records, interval, _ = self.observe(
            (0, 10, 10, 10), completion_tick=10
        )
        self.assertEqual([self.first], records)
        self.assertEqual((1000, 1002), interval)

    def test_late_final_page_rejects_even_with_valid_matching_record(self):
        for fetch_times in ((0, 10, 10, 11), (0, 10, 10, 12), (0, 12, 12, 12)):
            with self.subTest(fetch_times=fetch_times):
                with self.assertRaises(MetadataSourceError) as caught:
                    self.observe(fetch_times)
                self.assertEqual("timeout", caught.exception.code)

    def test_a_pair_finishing_at_the_deadline_is_too_late(self):
        fetch = Mock(side_effect=[self.page, self.empty] * 2)
        with (
            patch.object(time, "monotonic", side_effect=[0, 0, 0, 0, 10]),
            self.assertRaises(MetadataSourceError) as caught,
        ):
            scan_pair.stable_download(10, fetch)
        self.assertEqual("timeout", caught.exception.code)

    def test_late_completed_observation_rejects(self):
        with self.assertRaises(MetadataSourceError) as caught:
            self.observe((0, 10, 10, 10), completion_tick=11)
        self.assertEqual("timeout", caught.exception.code)

    def test_existing_failures_keep_precedence_over_late_deadline(self):
        changed = {"count": 1, "results": [dataset(unindexed="after")]}
        with self.assertRaises(MetadataSourceError) as caught:
            self.observe((0, 10, 10, 12), second=changed)
        self.assertEqual("source_content_changed", caught.exception.code)
        with self.assertRaises(MetadataSourceError) as caught:
            self.observe((0, 10, 12, 12), second=self.empty)
        self.assertEqual("source_incomplete", caught.exception.code)


class JsonContractTests(unittest.TestCase):
    def test_the_operator_clock_cannot_precede_the_epoch(self):
        with (
            patch.object(time, "time", return_value=-1),
            self.assertRaises(MetadataSourceError),
        ):
            scan_pair.operator_time()

    def test_canonical_is_utf8_sorted_and_has_no_newline(self):
        self.assertEqual(
            '{"a":1,"主題":"水"}'.encode(),
            compact_json({"主題": "水", "a": 1}),
        )
        with self.assertRaises(ValueError):
            compact_json({"number": float("nan")})

    def test_strict_json_accepts_exact_depth_and_number_token_caps(self):
        self.assertEqual(int("9" * 128), strict_json(b"9" * 128))
        nested = 0
        for _ in range(32):
            nested = [nested]
        self.assertEqual(nested, strict_json(b"[" * 32 + b"0" + b"]" * 32))

    def test_record_digest_uses_raw_canonical_lines(self):
        items = [dataset(unindexed="水"), dataset(2, unindexed="土")]
        expected = hashlib.sha256(
            b"".join(compact_json(item) + b"\n" for item in items)
        ).hexdigest()
        self.assertEqual(expected, scan_pair.records_digest(items))


if __name__ == "__main__":
    unittest.main()
