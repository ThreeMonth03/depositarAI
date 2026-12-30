"""CKAN page admission, limits, cursor order and skip reports."""

import itertools
import time
import unittest
from dataclasses import replace
from unittest.mock import patch

from depositarai.catalog import metadata, spatial
from depositarai.catalog.build import policy
from depositarai.operations.metadata_sync import (
    ckan,
    failures,
    scan,
    scan_pair,
    transport,
)
from depositarai.operations.metadata_sync.errors import MetadataSourceError
from depositarai.serialization import compact_json
from depositarai.site import BUILT_IN
from tests.metadata_sync.fixtures import dataset, keyset_page


class CollectTests(unittest.TestCase):
    def setUp(self):
        self.calls = []

    def collect(self, pages, *, rows=1, ticks=None):
        self.calls.clear()
        pages = iter(pages)

        def fetch(after_id, count, deadline, *, only_id=False):
            self.calls.append((after_id, count, deadline))
            page = next(pages)
            if isinstance(page, Exception):
                raise page
            return page

        clock = itertools.repeat(0) if ticks is None else iter(ticks)
        with (
            patch.object(time, "monotonic", side_effect=clock),
            patch.object(scan, "PAGE_ROWS", rows),
        ):
            return scan.collect(fetch, 10)

    def test_expired_deadline_refuses_before_fetch(self):
        with self.assertRaisesRegex(
            MetadataSourceError, "^refresh deadline exceeded$"
        ):
            self.collect([], ticks=[10])
        self.assertEqual([], self.calls)

    def test_non_dictionary_page_keeps_invalid_page_diagnostic(self):
        for page in (None, [], 1):
            with self.subTest(page=page):
                with self.assertRaises(MetadataSourceError) as caught:
                    self.collect([page])
                self.assertEqual("source_page_invalid", caught.exception.code)
                self.assertEqual([(None, 1, 10)], self.calls)

    def test_a_language_as_text_is_read_like_a_named_field(self):
        texts = ("eng", '["eng", "fra"]', " ")
        items = [dataset(n, language=text) for n, text in enumerate(texts)]
        pages = [{"count": 3, "results": items}, {"count": 0, "results": []}]
        named = replace(BUILT_IN, fields={"language": "language"})
        for site in (BUILT_IN, named):
            with self.subTest(site=site), patch.object(ckan, "SITE", site):
                records, check = self.collect(pages, rows=3)
                self.assertNotIn("refused_records", check)
                self.assertEqual(
                    [["eng"], ["eng", "fra"], []],
                    [record["language"] for record in records],
                )

    def test_only_active_files_supply_mapped_fields(self):
        site = replace(
            BUILT_IN,
            fields={
                "language": ["resources.language", "language"],
                "title": ["title_translated.en", "title"],
            },
        )
        files = [
            {"language": "eng"},
            {"state": "deleted", "language": "fra"},
        ]
        item = dataset(resources=files, title="水質", title_translated={})
        pages = [
            {"count": 1, "results": [item]},
            {"count": 0, "results": []},
        ]
        with patch.object(ckan, "SITE", site):
            records, _ = self.collect(pages)
        self.assertEqual(records[0]["language"], ["eng"])
        self.assertEqual(records[0]["title"], "水質")
        self.assertEqual(records[0]["resources"], files[:1])

    def test_large_catalog_names_the_setting_in_the_failure_receipt(self):
        page = {"count": 10001, "results": [dataset()]}
        with self.assertRaisesRegex(
            MetadataSourceError, "10001.*site.filter.*10000"
        ) as caught:
            self.collect([page])
        failure = failures.failure_diagnostic(caught.exception)
        self.assertEqual("source_catalog_too_large", failure["error_code"])
        self.assertIn("site.filter", failure["error_description"])
        self.assertIn("10000", failure["error_description"])

    def test_invalid_count_and_results_refuse_before_normalization(self):
        pages = [
            {"count": count, "results": [dataset()]}
            for count in (True, False, -1, 1.0, "1", None)
        ]
        pages.extend(
            {"count": 1, "results": items}
            for items in (None, (), [dataset(), dataset(2)])
        )
        for page in pages:
            with (
                self.subTest(page=page),
                patch.object(
                    metadata,
                    "normalize_package",
                    side_effect=AssertionError,
                ),
            ):
                with self.assertRaises(MetadataSourceError) as caught:
                    self.collect([page])
                self.assertEqual(
                    ("incomplete or oversized CKAN page",),
                    caught.exception.args,
                )

    def test_invalid_second_page_keeps_the_shape_diagnostic(self):
        pages = (
            {"count": 2, "results": [dataset()]},
            {"count": 9, "results": [dataset(2), dataset(3)]},
        )
        with self.assertRaises(MetadataSourceError) as caught:
            self.collect(pages)
        self.assertEqual("source_incomplete", caught.exception.code)
        self.assertEqual([(None, 1, 10), (dataset()["id"], 1, 10)], self.calls)

    def test_short_nonfinal_page_still_advances_to_empty_page(self):
        first, second = dataset(), dataset(2)
        with patch.object(policy, "MAX_ROWS", 2):
            records, check = self.collect(
                [
                    {"count": 1, "results": [first]},
                    {"count": 2, "results": [second]},
                    {"count": 0, "results": []},
                ],
                rows=2,
            )
        self.assertEqual([first, second], records)
        self.assertEqual(
            {
                "scanned_count": 2,
                "min_delta": -1,
                "max_delta": 1,
                "tolerance": 5,
            },
            check,
        )
        self.assertEqual(
            [(None, 2, 10), (first["id"], 2, 10), (second["id"], 2, 10)],
            self.calls,
        )

    def test_row_cap_applies_across_pages(self):
        with (
            patch.object(policy, "MAX_ROWS", 2),
            self.assertRaisesRegex(MetadataSourceError, "snapshot exceeds"),
        ):
            self.collect(
                [{"count": 1, "results": [dataset(i)]} for i in range(3)]
            )

    def test_multiple_pages_return_original_objects_in_order(self):
        items = [
            dataset(index, unindexed={"n": index}) for index in range(1, 6)
        ]
        pages = [
            {"count": 5, "results": items[:2]},
            {"count": 3, "results": items[2:4]},
            {"count": 1, "results": items[4:]},
            {"count": 0, "results": []},
        ]
        result, _ = self.collect(pages, rows=2)
        self.assertEqual(
            [
                (cursor, 2, 10)
                for cursor in (None, *(items[i]["id"] for i in (1, 3, 4)))
            ],
            self.calls,
        )
        self.assertEqual(5, len(result))
        for expected, actual in zip(items, result):
            self.assertIs(expected, actual)

    def test_invalid_record_rejects_without_normalizer_call(self):
        with patch.object(
            metadata, "normalize_package", side_effect=AssertionError
        ):
            with self.assertRaises(MetadataSourceError) as caught:
                self.collect([{"count": 1, "results": [None]}])
        self.assertEqual("source_record_invalid", caught.exception.code)

    def test_repeated_and_reversed_ids_are_not_sorted_or_skipped(self):
        for items in ([dataset(), dataset()], [dataset(2), dataset()]):
            with self.subTest(ids=[item["id"] for item in items]):
                with self.assertRaises(MetadataSourceError) as caught:
                    self.collect([{"count": 2, "results": items}], rows=2)
                self.assertEqual(
                    ("CKAN IDs are repeated or not in stable order",),
                    caught.exception.args,
                )
                self.assertEqual([(None, 2, 10)], self.calls)

    def test_record_normalization_error_precedes_duplicate_id(self):
        items = [dataset(), dataset(private=True)]
        with self.assertRaises(MetadataSourceError) as caught:
            self.collect([{"count": 2, "results": items}], rows=2)
        self.assertEqual("source_record_invalid", caught.exception.code)

    def test_a_broken_record_or_one_that_is_not_public_stops_all(self):
        for item in (
            None,
            {},
            dataset(id=None),
            dataset(id="water"),
            dataset(private=True),
            dataset(private=None),
            dataset(state="deleted"),
            dataset(state="draft"),
            dataset(private=True, language=5),
            dataset(name=None),
            dataset(type=""),
        ):
            # The size of a record doesn't hide that it isn't public.
            for limit in (policy.MAX_LINE_BYTES, 1):
                with (
                    self.subTest(item=item, limit=limit),
                    patch.object(policy, "MAX_LINE_BYTES", limit),
                    self.assertRaises(MetadataSourceError) as caught,
                ):
                    self.collect([{"count": 1, "results": [item]}])
                self.assertEqual(
                    "source_record_invalid", caught.exception.code
                )

    def collect_with_bad(self, bad, total):
        items = [
            dataset(number, **({"language": 5} if number <= bad else {}))
            for number in range(1, total + 1)
        ]
        pages = [
            {"count": total - start, "results": items[start : start + 500]}
            for start in range(0, total + 500, 500)
        ]
        pages[-1]["count"] = 0
        return items, self.collect(pages, rows=500)

    def test_bad_records_are_skipped_and_counted(self):
        items, (records, check) = self.collect_with_bad(5, 6)
        self.assertEqual([items[-1]], records)
        self.assertEqual(5, check["refused_records"])
        self.assertEqual(
            [item["id"] for item in items[:5]], check["refused_record_ids"]
        )
        self.assertEqual(
            {"language must be an array": 5}, check["refused_reasons"]
        )
        self.assertNotIn("oversized_records", check)

    def test_a_reason_does_not_name_the_record(self):
        items = [
            dataset(1, resources=[1]),
            dataset(2, type="harvest"),
            dataset(3),
        ]
        _, check = self.collect(
            [{"count": 3, "results": items}, {"count": 0, "results": []}],
            rows=3,
        )
        self.assertEqual(
            {
                "resources for <id> must contain objects": 1,
                "every dataset must have type=dataset": 1,
            },
            check["refused_reasons"],
        )

    def test_too_many_bad_records_stop_the_download(self):
        self.collect_with_bad(20, 1000)
        for bad, total in ((6, 299), (21, 1000), (6, 6)):
            with (
                self.subTest(bad=bad, total=total),
                self.assertRaises(MetadataSourceError) as caught,
            ):
                self.collect_with_bad(bad, total)
            error = caught.exception
            self.assertEqual("source_record_invalid", error.code)
            [check] = error.count_checks
            self.assertEqual(bad, check["refused_records"])
            self.assertEqual(min(bad, 20), len(check["refused_record_ids"]))

    def test_records_that_are_too_large_count_as_bad_too(self):
        small = [dataset(number) for number in range(1, 5)]
        large = [dataset(n, unindexed="x" * 99) for n in range(5, 8)]
        odd = [dataset(n, language=5) for n in range(8, 11)]
        limit = len(compact_json(small[0])) + 50
        with (
            patch.object(policy, "MAX_LINE_BYTES", limit),
            self.assertRaises(MetadataSourceError) as caught,
        ):
            self.collect(
                [
                    {"count": 10, "results": [*small, *large, *odd]},
                    {"count": 0, "results": []},
                ],
                rows=10,
            )
        self.assertEqual("source_record_invalid", caught.exception.code)
        [check] = caught.exception.count_checks
        self.assertEqual(
            (3, 3), (check["oversized_records"], check["refused_records"])
        )

    def test_cursor_must_exclude_the_previous_page_boundary(self):
        page = {"count": 1, "results": [dataset()]}
        with self.assertRaises(MetadataSourceError) as caught:
            self.collect([page, page])
        self.assertEqual("source_id_order", caught.exception.code)
        self.assertEqual([(None, 1, 10), (dataset()["id"], 1, 10)], self.calls)

    def test_line_limit_counts_original_utf8_bytes_and_newline(self):
        item, other = dataset(unindexed="水"), dataset(2)
        size = len(compact_json(item) + b"\n")
        pages = [
            {"count": 2, "results": [item]},
            {"count": 1, "results": [other]},
            {"count": 0, "results": []},
        ]
        with patch.object(policy, "MAX_LINE_BYTES", size):
            records, _ = self.collect(pages)
            self.assertIs(item, records[0])
        with patch.object(policy, "MAX_LINE_BYTES", size - 1):
            records, check = self.collect(pages)
            self.assertEqual([other], records)
            self.assertEqual(1, check["oversized_records"])
            self.assertEqual([item["id"]], check["oversized_record_ids"])
            self.assertEqual((0, 0), (check["min_delta"], check["max_delta"]))
            self.assertEqual(
                [None, item["id"], other["id"]], [c[0] for c in self.calls]
            )

    def test_collection_skips_township_membership(self):
        item = dataset(
            spatial={"type": "Point", "coordinates": [121.3, 24.56]}
        )
        pages = [{"count": 1, "results": [item]}, {"count": 0, "results": []}]
        with patch.object(
            spatial, "_intersecting_townships", side_effect=AssertionError
        ):
            records, _ = self.collect(pages)
            scan_pair.stored_record(item)
        self.assertEqual([item], records)

    def collect_large(self, large):
        """Read 1,200 records, some of them too large for one page of 500."""
        items = [
            dataset(n, unindexed="x" * large.get(n, 0)) for n in range(1, 1201)
        ]
        limit = 600 * len(compact_json(items[0]))
        asked = []

        def fetch(after_id, rows, _deadline, *, only_id=False):
            asked.append(rows)
            page = keyset_page(items, after_id, rows)
            if only_id:
                page["results"] = [{"id": r["id"]} for r in page["results"]]
            if len(compact_json(page)) > limit:
                raise MetadataSourceError(
                    "too large", code="source_page_limit"
                )
            return page

        with patch.object(policy, "MAX_LINE_BYTES", limit // 8):
            records, check = scan.collect(fetch, float("inf"))
        return items, records, check, asked

    def test_a_record_larger_than_a_page_is_left_out_and_named(self):
        items, records, check, asked = self.collect_large({700: 10**6})
        self.assertEqual(items[:699] + items[700:], records)
        self.assertEqual([items[699]["id"]], check["oversized_record_ids"])
        self.assertEqual((0, 0), (check["min_delta"], check["max_delta"]))
        # A normal scan asks four times. Finding the record halves the page.
        self.assertEqual(500, asked[0])
        self.assertEqual([500, 250, 125, 63, 31, 16], asked[1:7])
        self.assertLessEqual(len(asked), 4 + 12)

    def test_id_only_retry_cannot_supply_two_records(self):
        pages = [
            MetadataSourceError("", code="source_page_limit"),
            MetadataSourceError("", code="source_page_limit"),
            {"count": 2, "results": [dataset(), dataset(2)]},
            {"count": 0, "results": []},
        ]
        with self.assertRaises(MetadataSourceError) as caught:
            self.collect(pages, rows=2)
        self.assertEqual("source_incomplete", caught.exception.code)
        self.assertEqual(3, len(self.calls))

    def test_cursor_uses_raw_ids_but_uniqueness_ignores_case(self):
        identifier = dataset()["id"][:-1] + "a"
        first = dataset(id=identifier.upper())
        second = dataset(2, id=identifier)
        pages = [
            {"count": 2, "results": [first]},
            {"count": 1, "results": [second]},
            {"count": 0, "results": []},
        ]
        with self.assertRaises(MetadataSourceError) as caught:
            self.collect(pages)
        self.assertEqual("source_id_order", caught.exception.code)
        self.assertEqual(self.calls[1][0], identifier.upper())

    def test_id_only_retry_cannot_override_a_withdrawal(self):
        for flags in ({"private": True}, {"state": "deleted"}):
            with self.subTest(flags=flags):
                item = {"id": dataset()["id"], **flags}
                pages = [
                    MetadataSourceError("", code="source_page_limit"),
                    {"count": 1, "results": [item]},
                    {"count": 0, "results": []},
                ]
                with self.assertRaises(MetadataSourceError) as caught:
                    self.collect(pages)
                self.assertEqual(
                    "source_record_invalid", caught.exception.code
                )

    def test_large_records_that_fit_into_smaller_pages_are_read(self):
        sizes = dict.fromkeys(range(601, 610), 8_000)
        items, records, check, _ = self.collect_large(sizes)
        self.assertEqual(items, records)
        self.assertNotIn("oversized_records", check)

    def test_smaller_pages_keep_the_delay_between_requests(self):
        replies = [
            MetadataSourceError("", code="source_page_limit"),
            keyset_page([{"id": dataset()["id"]}], None, 1),
            keyset_page([], None, 1),
        ]
        with (
            patch.object(ckan, "_fetch_result", side_effect=replies) as sent,
            patch.object(transport, "time") as clock,
            patch.object(time, "monotonic", return_value=0),
            patch.object(scan, "PAGE_ROWS", 1),
        ):
            clock.monotonic.return_value = 0
            fetch, _ = scan_pair.paced_fetches(1000)
            with self.assertRaises(MetadataSourceError):
                scan.collect(fetch, 1000)
        self.assertEqual(2, clock.sleep.call_count)
        queries = [call.args[0].full_url for call in sent.call_args_list]
        self.assertEqual(
            [False, True, False], ["fl=id" in query for query in queries]
        )

    def test_receipt_bounds_the_number_of_oversized_record_ids(self):
        items = [
            dataset(number, unindexed="水" * 100) for number in range(1, 24)
        ]
        last = dataset(24)
        rows = [*items, last]
        pages = [
            {"count": len(rows), "results": rows},
            {"count": 0, "results": []},
        ]
        with (
            patch.object(
                policy,
                "MAX_LINE_BYTES",
                len(compact_json(last)) + 1,
            ),
            self.assertRaises(MetadataSourceError) as caught,
        ):
            self.collect(pages, rows=len(rows))
        [check] = caught.exception.count_checks
        self.assertEqual(23, check["oversized_records"])
        self.assertEqual(
            [item["id"] for item in items[:20]], check["oversized_record_ids"]
        )

    def test_expanded_limit_counts_skipped_records(self):
        first, last = dataset(unindexed="水" * 100), dataset(2)
        first_size = len(compact_json(first)) + 1
        limit = first_size + len(compact_json(last))
        with (
            patch.object(policy, "MAX_LINE_BYTES", first_size - 1),
            patch.object(policy, "MAX_EXPANDED_BYTES", limit),
            self.assertRaises(MetadataSourceError) as caught,
        ):
            self.collect(
                [
                    {"count": 2, "results": [first]},
                    {"count": 1, "results": [last]},
                ]
            )
        self.assertEqual("source_snapshot_limit", caught.exception.code)
        self.assertEqual([(None, 1, 10), (first["id"], 1, 10)], self.calls)

    def test_expanded_limit_counts_both_pages_without_dropping_items(self):
        items = [dataset(), dataset(2)]
        size = sum(len(compact_json(item) + b"\n") for item in items)
        pages = [
            {"count": 2 - i, "results": [item]} for i, item in enumerate(items)
        ]
        pages.append({"count": 0, "results": []})
        with patch.object(policy, "MAX_EXPANDED_BYTES", size):
            self.assertEqual(items, self.collect(pages)[0])
        with (
            patch.object(policy, "MAX_EXPANDED_BYTES", size - 1),
            self.assertRaisesRegex(
                MetadataSourceError, "snapshot exceeds its byte limit"
            ),
        ):
            self.collect(pages)
        self.assertEqual([(None, 1, 10), (dataset()["id"], 1, 10)], self.calls)

    def test_clock_expiry_before_second_page_does_not_fetch_it(self):
        with self.assertRaisesRegex(
            MetadataSourceError, "^refresh deadline exceeded$"
        ):
            self.collect([{"count": 2, "results": [dataset()]}], ticks=[0, 10])
        self.assertEqual([(None, 1, 10)], self.calls)

    def test_fetch_error_is_not_retried_or_translated(self):
        error = OSError("synthetic metadata fetch failure")
        with self.assertRaises(OSError) as caught:
            self.collect([error])
        self.assertIs(error, caught.exception)
        self.assertEqual([(None, 1, 10)], self.calls)
