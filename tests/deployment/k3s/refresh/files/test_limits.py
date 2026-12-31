"""How many files, bytes and seconds one night has."""

import gzip
import json
from collections import Counter
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from depositarai.operations.deployment.refresh import (
    reader,
    status,
)
from depositarai.operations.documents import (
    extractor,
    file_turns,
    pending_extraction,
)
from depositarai.operations.metadata_sync import transport
from depositarai.operations.metadata_sync.errors import MetadataSourceError
from depositarai.site import SITE
from tests.metadata_sync.fixtures import Response

from .stand_in_reader import (
    ROBOTS,
    PendingExtractionFixture,
    entries,
    file_entry,
    report_of,
)


class RoomTests(PendingExtractionFixture):
    def test_no_file_starts_that_the_time_is_too_short_for(self):
        self.add_files(file_entry(1), file_entry(2))
        self.cfg["files"] = {"minutes": 1}
        expected = self.without_files()
        result, _ = self.night()
        self.assert_nothing_happened(result, expected, "time_up")
        self.assertEqual([], self.requests)
        self.assertEqual(2, result["files"]["waiting"])
        self.assertNotIn("next_step", self.last_run())

        # The first file fits, and the second doesn't.
        self.cfg["files"] = {"minutes": 2}
        self.robots = b"User-agent: *\nCrawl-delay: 30\n"
        result, _ = self.night(16)
        self.assertEqual("time_up", result["files"]["stopped_by"])
        self.assertEqual(1, result["files"]["read"])
        self.assertEqual(1, len(self.texts()))

    def test_a_large_file_gets_more_time_for_its_download(self):
        large = file_entry(1, size=extractor.MAX_INPUT_BYTES)
        self.add_files(large)
        self.cfg["files"] = {"minutes": 2}
        result, _ = self.night()
        self.assertEqual("time_up", result["files"]["stopped_by"])

        self.cfg["files"] = {}
        seconds = {}

        def read_page(request, deadline, **options):
            seconds[request.full_url] = deadline - self.tick
            return self.read_page(request, deadline, **options)

        self.use_patch(transport, "read_page", read_page)
        result, _ = self.night(16)
        self.assertEqual(1, result["files"]["read"])
        self.assertAlmostEqual(25, seconds[ROBOTS])
        self.assertAlmostEqual(100, seconds[large["url"]])

    def test_a_small_file_fits_after_a_large_one_that_does_not(self):
        small = file_entry(1)
        # It has changed last, so it comes first.
        large = file_entry(2, size=extractor.MAX_INPUT_BYTES)
        self.add_files(small, large)
        self.cfg["files"] = {"minutes": 2}
        result, _ = self.night()
        self.assertEqual("time_up", result["files"]["stopped_by"])
        self.assertEqual(1, result["files"]["waiting"])
        self.assertEqual([ROBOTS, small["url"]], [u for u, _ in self.requests])
        self.assertEqual({small["id"]}, self.tried().keys())

    def test_the_oldest_file_that_fits_gets_the_first_turn(self):
        large = file_entry(1, size=extractor.MAX_INPUT_BYTES)
        self.cfg["files"] = {"minutes": 2, "per_night": 1}
        for file in (large, file_entry(2), file_entry(3)):
            self.add_files(file)
        self.night()
        self.assertEqual({file_entry(2)["id"]}, self.tried().keys())

    def test_a_file_that_is_too_large_for_tonight_waits(self):
        large = file_entry(2, size=2 * 1024**2)
        # The robots file has already used part of the nightly allowance.
        exact = file_entry(1, size=1024**2 - len(self.robots))
        self.add_files(exact, large)
        self.cfg["files"] = {"mebibytes": 1}
        result, _ = self.night()
        self.assertEqual(1, result["files"]["read"])
        self.assertEqual(1, result["files"]["waiting"])
        self.assertEqual({exact["id"]}, self.texts().keys())
        self.assertNotIn(large["url"], [url for url, _ in self.requests])

    def test_a_file_that_is_larger_than_its_record_says_is_refused(self):
        file = file_entry(1)
        self.add_files(file)
        self.use_patch(extractor, "MAX_INPUT_BYTES", file["size"])
        self.contents[file["url"]] = bytes(file["size"] + 1)
        result, _ = self.night()
        self.assertEqual({"size": 1}, result["files"]["causes"])

    def test_many_changes_at_the_source_leave_no_room_for_files(self):
        self.add_files(file_entry(1))
        for row in self.rows[1:8]:
            row["title"] += " (new)"
        expected = self.without_files()
        result, _ = self.night()
        self.assert_nothing_happened(result, expected, "many_changes")
        self.assertEqual([], self.requests)

    def test_places_from_file_texts_are_no_changes_at_the_source(self):
        # Tonight's catalog gets the texts of earlier nights after this count.
        for number in range(1, 10):
            self.add_files(file_entry(number))
        self.answer = lambda raw: report_of(raw, "Site: 23.971, 121.601")
        with patch.object(pending_extraction, "LEAST", 40):
            self.night()
        self.assertEqual(9, self.areas()["file_coordinates"])

        self.add_files(file_entry(10))
        result, _ = self.night(16)

        self.assertEqual(1, result["files"]["read"], result["files"])
        self.assertEqual(10, self.areas()["file_coordinates"])

    def areas(self):
        """Count the areas in the catalog of the site by their origin."""
        path = Path(self.state()["active"]["bundle_path"])
        with gzip.open(path / pending_extraction.CORPUS) as lines:
            return Counter(
                json.loads(line)["extent"]["provenance"] for line in lines
            )


class SmallCatalogTests(PendingExtractionFixture):
    document_count, least = 12, pending_extraction.LEAST

    def test_three_large_csvs_leave_room_for_a_small_one(self):
        self.cfg["files"] = {"minutes": 2}
        small = file_entry(1, format="CSV")
        large = [
            file_entry(n, format="CSV", size=extractor.MAX_INPUT_BYTES)
            for n in (2, 3, 4)
        ]
        self.add_files(small, *large)
        self.answer = lambda raw: report_of(raw, columns=["Site", "Date"])
        result, _ = self.night()
        self.assertEqual(1, result["files"]["read"])
        self.assertEqual({small["id"]}, self.texts().keys())
        self.assertEqual([ROBOTS, small["url"]], [u for u, _ in self.requests])
        self.assertEqual({small["id"]}, self.tried().keys())

    def test_only_retained_texts_fill_the_dataset(self):
        files = [file_entry(n) for n in range(1, 7)]
        self.add_files(*files)
        self.contents[files[-1]["url"]] = MetadataSourceError(
            "", http_status=404
        )
        blocked = files[-2]["id"]
        self.robots = (
            f"User-agent: *\nDisallow: /dataset/d/resource/{blocked}/\n"
        ).encode()
        result, _ = self.night()
        self.assertEqual(3, result["files"]["read"])
        self.assertEqual(1, result["files"]["failed"])
        self.assertEqual(
            {file["id"] for file in files[1:4]}, self.texts().keys()
        )
        self.assertEqual(
            {ROBOTS, *(file["url"] for file in files[1:4] + files[-1:])},
            {u for u, _ in self.requests},
        )
        self.night(16)
        self.assertEqual([], self.requests)

    def test_oversized_files_cannot_block_a_smaller_one_every_night(self):
        self.cfg["files"] = {"mebibytes": 1, "per_night": 1}
        small = file_entry(1)
        large = [file_entry(n, size=2**21) for n in (2, 3, 4)]
        self.add_files(small, *large)
        result, _ = self.night()
        self.assertEqual(1, result["files"]["read"])
        self.assertEqual({small["id"]}, self.texts().keys())
        self.assertEqual([ROBOTS, small["url"]], [u for u, _ in self.requests])

    def test_a_long_renamed_dataset_can_outgrow_its_file_link(self):
        self.add_files(file_entry(1))
        self.night()
        self.assertEqual(1, len(self.texts()))
        self.rows[-1]["name"] = "水" * 220
        result, _ = self.night(16)
        self.assertEqual("refreshed", result["status"])
        self.assertEqual({}, self.texts())

    def test_a_small_catalog_can_get_many_datasets_in_one_night(self):
        """Six of twelve are far more than 5 %."""
        for row in self.rows[1:6]:
            row["title"] += " (new)"
        self.add_files(file_entry(1), file_entry(2))
        result, _ = self.night()
        self.assertEqual("refreshed", result["status"])
        self.assertEqual(2, result["files"]["read"])
        self.assertEqual(2, len(self.texts()))
        self.assertEqual(self.document_count - 5, result["reused_documents"])


def test_the_last_stage_has_its_seconds_too(monkeypatch):
    clock = iter([0, 3, 10])
    monkeypatch.setattr(status.time, "monotonic", lambda: next(clock))
    progress = status.Progress()
    progress.stage = "commit"
    assert progress.details()["seconds"] == {"config": 3, "commit": 7}


def test_every_byte_that_arrives_counts_for_the_night(monkeypatch):
    now = [0.0]
    clock = SimpleNamespace(
        monotonic=lambda: now[0],
        sleep=lambda seconds: now.append(now.pop() + seconds),
    )
    monkeypatch.setattr(transport, "time", clock)

    class SlowResponse(Response):
        def read1(self, size):
            part = super().read1(size)
            now.append(now.pop() + 20)
            return part

    kib = 1024
    size = "Content-Length"
    answers = iter(
        [
            Response(b"", []),
            Response(bytes(200 * kib), []),
            # The connection breaks.
            Response(bytes(100 * kib), [], headers={size: str(300 * kib)}),
            # The time is over after two parts of 64 KiB.
            SlowResponse(bytes(200 * kib), []),
            Response(b"", [], headers={size: str(700 * kib)}),
            # One byte more tells that the file is too large.
            Response(bytes(2**21), []),
        ]
    )
    connection = Mock()
    connection.getresponse.side_effect = answers
    monkeypatch.setattr(transport, "_PageConnection", lambda *_: connection)

    limits = pending_extraction.Limits(mebibytes=1)
    site = pending_extraction._Site(limits, 1000)
    seen = []
    for _ in range(5):
        try:
            code = len(site.get("https://example.org/a.pdf", kib)) // kib
        except MetadataSourceError as error:
            code = error.code
        seen.append((code, site.bytes_left))
    assert seen == [
        (200, 824 * kib),
        ("source_connection_failed", 724 * kib),
        ("timeout", 596 * kib),
        ("source_page_limit", 596 * kib),
        ("source_page_limit", -1),
    ]


@pytest.mark.parametrize(
    "changes",
    [
        {"format": "XLSX"},
        {"size": None},
        {"size": 0},
        {"size": extractor.MAX_INPUT_BYTES + 1},
        {"last_modified": None},
        {"last_modified": "yesterday"},
        {"url": "https://example.org/dataset/d/1.pdf"},
        {"url": SITE.address + "/dataset/one file.pdf"},
        {"url": SITE.address + "/dataset/../api/3/action/x.pdf"},
    ],
)
def test_a_file_that_the_catalog_cannot_keep_is_never_asked_for(changes):
    files = entries([file_entry(1, **changes)])
    assert not file_turns.waiting(files, {}, {}, date(2026, 12, 15))


@pytest.mark.parametrize(
    "settings",
    [
        {"per_night": -1},
        {"reread_per_night": -1},
        {"reread_per_night": True},
        {"per_night": "30"},
        {"minutes": 0},
        {"pause_seconds": 0},
        {"mebibytes": True},
        {"unknown": 1},
    ],
)
def test_wrong_settings_are_refused(settings):
    with pytest.raises((TypeError, ValueError)):
        reader.limits({"files": settings})


def test_the_defaults_are_those_of_the_guide():
    assert vars(reader.limits({})) == {
        "per_night": 30,
        "reread_per_night": 3,
        "minutes": 10,
        "mebibytes": 200,
        "pause_seconds": 10,
    }
