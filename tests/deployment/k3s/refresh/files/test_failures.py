"""No file, source or reader that fails can harm the catalog."""

import json
import os
import queue
import socket
import socketserver
import subprocess
import threading
import time
from http.client import InvalidURL
from http.server import BaseHTTPRequestHandler
from unittest.mock import Mock, patch

import pytest

from depositarai import private_io
from depositarai.catalog.build import normalize
from depositarai.catalog.errors import CatalogError
from depositarai.operations.deployment.refresh import (
    candidate,
    reader,
)
from depositarai.operations.deployment.refresh import (
    cluster as refresh_cluster,
)
from depositarai.operations.documents import file_turns, pending_extraction
from depositarai.operations.metadata_sync import transport
from depositarai.operations.metadata_sync.errors import MetadataSourceError
from tests.support.private_files import private_text

from .stand_in_reader import (
    ROBOTS,
    TOO_SLOW_FOR_VERSION_4,
    KilledError,
    PendingExtractionFixture,
    file_entry,
    report_of,
)


def sent(raw):
    return json.dumps(report_of(raw, "text")).encode()


class BadNightTests(PendingExtractionFixture):
    """The site gets the catalog that it would have had without the files."""

    def test_last_download_and_actual_tries_survive_the_retry_limit(self):
        file = file_entry(1)
        self.add_files(file)
        self.contents[file["url"]] = MetadataSourceError(
            "private", code="source_http_status", http_status=404
        )
        self.night(15)
        entry = self.tried()[file["id"]]
        self.assertEqual(
            ("not-found", 404, 1),
            (entry["reason"], entry["http_status"], entry["attempts"]),
        )
        self.assertNotIn("private", json.dumps(entry))
        self.contents[file["url"]] = b"scan"
        self.answer = lambda raw: report_of(
            raw, status="empty_text", may_require_ocr=True
        )
        self.night(16)
        entry = self.tried()[file["id"]]
        self.assertEqual("empty", entry["status"])
        self.assertEqual(2, entry["attempts"])
        self.assertEqual(3, entry["tries"])
        self.assertNotIn("http_status", entry)

    def test_the_reader_is_not_the_publisher(self):
        file = file_entry(1)
        self.add_files(file)

        def refused(raw):
            raise MetadataSourceError(
                "private", code="source_http_status", http_status=404
            )

        self.answer = refused
        self.night()
        entry = self.tried()[file["id"]]
        self.assertEqual("reader", entry["reason"])
        self.assertNotIn("http_status", entry)

    def test_reader_distinguishes_format_password_and_parse_errors(self):
        files = [file_entry(n) for n in range(3)]
        self.add_files(*files)
        answers = {
            self.contents[files[0]["url"]]: {
                "status": "unsupported_format",
                "detected_mime": "text/html",
            },
            self.contents[files[1]["url"]]: {
                "status": "parse_error",
                "password_required": True,
            },
            self.contents[files[2]["url"]]: {"status": "parse_error"},
        }
        self.answer = lambda raw: report_of(raw, **answers[raw])
        self.night()
        tried = self.tried()
        self.assertEqual(
            ["unsupported_format", "protected", "parse_error"],
            [tried[file["id"]]["reason"] for file in files],
        )
        self.assertEqual({1}, {entry["attempts"] for entry in tried.values()})

    def test_a_file_that_breaks_the_reader_changes_nothing(self):
        def raises(error):
            def answer(raw):
                raise error

            return answer

        stopped = MetadataSourceError("", code="source_http_5xx")
        answers = {
            "hangs": raises(TimeoutError()),
            "dies": raises(OSError("connection reset")),
            "stopped by the service": raises(stopped),
            "nonsense": lambda raw: "nonsense",
            "no JSON": lambda raw: b"<html>",
            "too much": lambda raw: report_of(raw, "x" * 65537),
            "a byte too many": lambda raw: sent(raw).ljust(2**19 + 1),
            "a key twice": lambda raw: sent(raw)[:-1] + b',"status":"ok"}',
            "another file": lambda raw: report_of(raw + b"!", "text"),
            "another type": lambda raw: report_of(raw, "a", ["a"]),
        }
        self.add_files(file_entry(1))
        for day, (name, answer) in enumerate(answers.items(), start=1):
            with self.subTest(name):
                # Another version of the file, so that it is due again.
                self.rows[-1]["resources"][0]["size"] = 1000 + day
                self.extent([120.0, day])
                self.answer = answer
                expected = self.without_files()
                result, errors = self.night(day)
                self.assert_nothing_happened(result, expected, None)
                self.assertEqual(1, result["files"]["failed"])
                self.assertEqual(1, len(self.reads))
                self.assertEqual("", errors)

    def test_a_report_of_the_largest_size_is_read(self):
        self.add_files(file_entry(1))
        self.answer = lambda raw: sent(raw).ljust(2**19)
        self.assertEqual(1, self.night()[0]["files"]["read"])

    def test_a_text_that_the_build_refuses_does_not_get_there(self):
        self.add_files(file_entry(1))
        real = normalize.resource_enrichment

        def refuse(dataset, entries, *args, **options):
            if any("水溫" in entry["index_text"] for entry in entries):
                raise CatalogError("refused")
            return real(dataset, entries, *args, **options)

        self.use_patch(normalize, "resource_enrichment", refuse)
        expected = self.without_files()
        result, _ = self.night()
        self.assert_nothing_happened(result, expected, None)
        self.assertEqual(1, result["files"]["failed"])

    def test_an_empty_file_is_no_failure_of_the_reader(self):
        file = file_entry(1)
        self.add_files(file)
        self.contents[file["url"]] = b""
        result, _ = self.night()
        self.assertEqual({"size": 1}, result["files"].get("causes"))
        self.assertEqual([], self.reads)

    def test_three_missing_files_leave_room_for_the_fourth(self):
        self.use_patch(pending_extraction, "LEAST", 40)
        good = file_entry(1)
        for file in (good, *map(file_entry, (2, 3, 4))):
            self.add_files(file)
            if file != good:
                self.contents[file["url"]] = MetadataSourceError(
                    "private", code="source_http_status", http_status=404
                )
        result, _ = self.night()
        files = result["files"]
        self.assertEqual((3, 1), (files["failed"], files["read"]))
        self.assertEqual({"not-found": 3}, files["causes"])
        self.assertNotIn("stopped_by", files)
        self.assertNotIn("private", json.dumps(files))
        self.assertNotIn(good["url"], json.dumps(files))
        self.assertIn(good["id"], self.texts())
        self.assertIn("gone", result["next_step"])

    def test_answers_without_a_length_do_not_stop_the_site(self):
        self.use_patch(pending_extraction, "LEAST", 40)
        unsure = MetadataSourceError("", code="source_length_missing")
        # The same answer for these rules forbids nothing.
        self.robots = unsure
        good = file_entry(1)
        for file in (good, *map(file_entry, (2, 3, 4))):
            self.add_files(file)
            if file != good:
                self.contents[file["url"]] = unsure
        files = self.night()[0]["files"]
        self.assertEqual({"size": 3}, files["causes"])
        self.assertNotIn("stopped_by", files)
        self.assertEqual({good["id"]}, set(self.texts()))
        self.assertEqual([good["url"]], [url for url, _ in self.requests[-1:]])

    def test_six_file_failures_end_even_a_mixed_night(self):
        self.use_patch(pending_extraction, "LEAST", 40)
        errors = [
            MetadataSourceError("", http_status=400),
            MetadataSourceError("", http_status=414),
            MetadataSourceError("", code="source_page_limit"),
            MetadataSourceError("", code="source_http_headers"),
            InvalidURL("private"),
            MetadataSourceError("", http_status=302),
        ]
        self.add_files(file_entry(1))
        self.add_files(file_entry(5))
        for number, error in zip((2, 3, 4, 6, 7, 8), errors, strict=True):
            file = file_entry(number)
            self.add_files(file)
            self.contents[file["url"]] = error
        result, _ = self.night()
        files = result["files"]
        self.assertEqual("many_failures", files["stopped_by"])
        self.assertEqual(1, files["waiting"])
        self.assertEqual(8, len(self.requests))
        self.assertEqual(1, files["read"])
        self.assertEqual(
            {
                "http": 2,
                "size": 1,
                "headers": 1,
                "invalid-url": 1,
                "redirect": 1,
            },
            files["causes"],
        )
        self.assertNotIn("private", json.dumps(self.tried()))
        self.assertIn("file-problems", result["next_step"])

    def test_no_file_waits_beside_three_texts_of_its_dataset(self):
        self.add_files(*map(file_entry, range(1, 8)))
        self.cfg["files"] = {"per_night": 3}
        files = self.night()[0]["files"]
        self.assertEqual((3, 0), (files["read"], files["waiting"]))

    def test_three_failures_in_a_row_end_the_night(self):
        self.add_files(*map(file_entry, (1, 2, 3)))
        self.add_files(*map(file_entry, (4, 5)))

        def dies(raw):
            raise OSError

        gone = MetadataSourceError("", code="source_http_5xx", http_status=503)
        for day, reason in ((15, "reader_failed"), (16, "source_refused")):
            with self.subTest(reason):
                if reason == "reader_failed":
                    self.answer = dies
                else:
                    self.contents = dict.fromkeys(self.contents, gone)
                    self.extent([120.0, day])
                expected = self.without_files()
                result, _ = self.night(day)
                self.assert_nothing_happened(result, expected, reason)
                self.assertEqual(3, result["files"]["failed"])
                cause = "reader" if reason == "reader_failed" else "http"
                self.assertEqual({cause: 3}, result["files"]["causes"])
                self.assertEqual(2, result["files"]["waiting"])
                self.assertEqual(4, len(self.requests))
                # The operator sees it, although the night has worked.
                self.assertEqual("files_" + reason, result["reason"])
                last_run = self.last_run()
                self.assertEqual("refreshed", last_run["status"])
                self.assertEqual("files_" + reason, last_run["reason"])
                self.assertIn("files-of-new-datasets", last_run["next_step"])

    def test_one_dataset_with_broken_files_does_not_end_the_night(self):
        broken = [*map(file_entry, (2, 3, 4))]
        self.add_files(*broken)
        self.add_files(file_entry(1))
        gone = MetadataSourceError(
            "", code="source_http_status", http_status=410
        )
        self.contents |= {entry["url"]: gone for entry in broken}
        result, _ = self.night()
        files = result["files"]
        self.assertEqual((1, 3), (files["read"], files["failed"]))
        self.assertNotIn("stopped_by", files)

    def test_a_reader_that_ends_itself_gets_the_time_to_come_back(self):
        self.add_files(file_entry(1), file_entry(2))

        def ends(raw):
            self.answer = self.read_file
            self.reader_is_away = away
            raise OSError("connection reset")

        for day, away, read, stopped_by in (
            (15, 5, 1, None),
            (16, 1000, 0, "reader_failed"),
        ):
            with self.subTest(away=away):
                self.rows[-1]["resources"] = [
                    file_entry(number, size=1000 + day) for number in (1, 2)
                ]
                self.answer = ends
                self.reader_is_away = 0
                result, _ = self.night(day)
                self.assertEqual("refreshed", result["status"])
                files = result["files"]
                self.assertEqual((1, read), (files["failed"], files["read"]))
                self.assertEqual(stopped_by, files.get("stopped_by"))

    def test_a_reader_that_does_not_start_asks_the_source_for_nothing(self):
        self.add_files(file_entry(1))
        self.reader_starts = False
        for day in (15, 16):
            self.extent([120.0, day])
            expected = self.without_files()
            result, _ = self.night(day)
            self.assert_nothing_happened(
                result, expected, "reader_not_started"
            )
            self.assertEqual([], self.requests)
            self.assertEqual({}, self.tried())
            self.assertEqual(1, result["files"]["waiting"])
            self.assertEqual(
                "files_reader_not_started", self.last_run()["reason"]
            )

    def test_the_source_can_forbid_files(self):
        self.add_files(file_entry(1))
        rules = (
            b"User-agent: *\nDisallow: /dataset/*/download/\n",
            MetadataSourceError("", code="source_http_5xx"),
            b"\xff",
        )
        for day, robots in enumerate(rules, start=1):
            with self.subTest(robots=robots):
                self.extent([120.0, day])
                self.robots = robots
                expected = self.without_files()
                result, _ = self.night(day)
                self.assert_nothing_happened(
                    result, expected, "source_refused"
                )
                self.assertEqual([ROBOTS], [url for url, _ in self.requests])
                self.assertEqual({"robots": 1}, result["files"]["causes"])

    def test_a_slow_disk_takes_no_try_from_a_file(self):
        first, second = file_entry(2), file_entry(1)
        self.add_files(first, second)
        self.cfg["files"] = {"minutes": 2}
        gone = MetadataSourceError("", http_status=404)
        self.contents = dict.fromkeys(self.contents, gone)
        self.night()
        self.assertEqual(2, len(self.requests[1:]))
        before = self.tried()

        write = private_io.write_file

        def slowly(fd, name, *args, **options):
            self.tick += 60 if name == pending_extraction.MEMORY else 0
            return write(fd, name, *args, **options)

        self.use_patch(private_io, "write_file", slowly)
        result, _ = self.night(16)
        self.assertEqual("time_up", result["files"]["stopped_by"])
        self.assertEqual(2, result["files"]["waiting"])
        self.assertEqual([ROBOTS], [url for url, _ in self.requests])
        self.assertEqual(before, self.tried())

    def test_the_reader_has_to_answer_before_the_night_ends(self):
        self.add_files(file_entry(1))
        self.cfg["files"] = {"minutes": 2}

        def slowly(request, deadline, **options):
            content = self.read_page(request, deadline, **options)
            # A little longer than a download may take.
            self.tick += 80 if request.full_url in self.contents else 0
            return content

        self.use_patch(transport, "read_page", slowly)
        self.night()
        # The file for robots comes 10 seconds after the start.
        started = self.requests[0][1] - 10
        self.assertEqual([started + 120], self.reader_deadlines)

    def test_a_lost_text_is_a_change_of_its_dataset(self):
        for number in range(1, 9):
            self.add_files(file_entry(number))
        self.cfg["files"] = {"per_night": 0}
        self.night(12)
        self.cfg["files"] = {}
        self.night(13)
        self.night(14)
        self.assertEqual(8, len(self.texts()))
        for row in self.rows[-8:]:
            row["resources"][0]["hash"] = "another"
        result, _ = self.night(15)
        self.assertEqual({}, self.texts())
        self.assertEqual("many_changes", result["files"]["stopped_by"])
        self.assertEqual("refreshed", result["status"])

    def test_a_damaged_list_of_tries_starts_again(self):
        self.use_patch(pending_extraction, "MAX_MEMORY_BYTES", 1000)
        self.add_files(file_entry(1))
        path = self.root / pending_extraction.MEMORY
        damaged = (
            *(b"", b"[]", b"{", b'{"tried": []}', b'{"tried": {"a": {}}}'),
            b'{"tried": {"a": {"fingerprint": "", "tries": 1, "day": 1}}}',
            b'{"tried": {}}' + b" " * 1000,
        )
        for day, content in enumerate(damaged, start=1):
            with self.subTest(content=content[:60]):
                # Another version of the file, so that it is due again.
                self.rows[-1]["resources"][0]["size"] = 1000 + day
                path.write_bytes(content)
                path.chmod(0o600)
                result, errors = self.night(day)
                self.assertEqual(1, result["files"]["read"], errors)
                self.assertIn("k3s_refresh_files_list_damaged", errors)
                aside = path.with_name("files.json.damaged")
                self.assertEqual(content, aside.read_bytes())

    def test_a_reader_that_does_not_stop_is_no_problem_for_the_night(self):
        self.add_files(file_entry(1))
        kube_call = self.cluster.call

        def refuse(verb, kind, *args, **options):
            if verb == "patch" and args[0] == reader.NAME:
                raise subprocess.CalledProcessError(1, "patch")
            return kube_call(verb, kind, *args, **options)

        self.use_patch(self.cluster, "call", refuse)
        result, errors = self.night()
        self.assertEqual(1, result["files"]["read"])
        self.assertEqual(2, errors.count("k3s_refresh_reader_failed"))


class ThreeTriesTests(PendingExtractionFixture):
    document_count = 75

    def test_a_text_that_breaks_the_night_gets_three_tries(self):
        self.add_files(file_entry(1))
        stage = candidate.stage

        def break_with_a_text(*args, **options):
            if self.reads:
                raise ValueError
            return stage(*args, **options)

        self.use_patch(candidate, "stage", break_with_a_text)
        nights = {
            day: self.night(day)[0] for day in (1, 2, 3, 4, 5, 10, 11, 12, 20)
        }
        lost = [day for day, r in nights.items() if r["status"] == "failed"]
        self.assertEqual([1, 3, 10], lost)
        self.assertEqual(
            [2, 4, 11],
            [
                day
                for day, result in nights.items()
                if result["files"].get("stopped_by") == "last_night_unused"
            ],
        )
        # The source no longer has the file, so the list forgets it.
        self.rows[-1]["resources"] = []
        self.night(21)
        self.assertEqual({}, self.tried())


def test_a_damaged_attempt_cannot_count_as_a_read(tmp_path):
    key, entry = next(iter(TOO_SLOW_FOR_VERSION_4.items()))
    old = {**entry}
    del old["reader_version"]
    private_text(
        tmp_path / pending_extraction.MEMORY,
        json.dumps({"tried": {key: old}}),
    )
    with private_io.opened_directory(tmp_path) as fd:
        assert pending_extraction.read_memory(fd)["tried"] == {key: old}
    for change in ({"reader_version": 0}, {"reason": "unknown"}):
        raw = json.dumps({"tried": {key: {**entry, **change}}})
        private_text(tmp_path / pending_extraction.MEMORY, raw)
        with private_io.opened_directory(tmp_path) as fd:
            with pytest.raises(ValueError):
                pending_extraction.read_memory(fd)


def test_a_broken_file_step_reports_its_own_failure(tmp_path):
    step = pending_extraction.PendingExtraction(
        Mock(), pending_extraction.Limits(), tmp_path, "a" * 64
    )
    with patch.object(step, "_read", side_effect=RuntimeError):
        result = step((tmp_path, Mock()), {}, {}, float("inf"))
    assert result["stopped_by"] == "step_failed"


def test_unchanged_attempts_need_no_final_write(tmp_path):
    memory = pending_extraction._memory
    path = tmp_path / pending_extraction.MEMORY
    with memory(tmp_path):
        pass
    before = path.read_bytes()
    with patch.object(os, "fsync", wraps=os.fsync) as sync:
        with memory(tmp_path) as (state, _):
            state["tried"] = {}
        sync.assert_not_called()
    assert path.read_bytes() == before


def test_last_successful_save_sets_the_baseline(tmp_path):
    memory = pending_extraction._memory
    path = tmp_path / pending_extraction.MEMORY
    with patch.object(os, "fsync", wraps=os.fsync) as sync:
        with memory(tmp_path) as (state, save):
            state["catalog"] = "first"
            save()
            assert sync.call_count == 2
            state["catalog"] = "second"
            save()
            assert sync.call_count == 4
        assert sync.call_count == 4
    assert json.loads(path.read_bytes()) == state


def test_a_failed_save_does_not_count_as_a_success(tmp_path):
    memory = pending_extraction._memory
    path = tmp_path / pending_extraction.MEMORY
    with memory(tmp_path) as (state, save):
        state["catalog"] = "first"
        save()
        state["catalog"] = "second"
        with (
            patch.object(os, "fsync", side_effect=OSError),
            pytest.raises(OSError),
        ):
            save()
    assert json.loads(path.read_bytes()) == state


class NextNightTests(PendingExtractionFixture):
    def test_each_file_has_a_saved_attempt_before_the_reader_starts(self):
        files = [file_entry(1), file_entry(2)]
        self.add_files(*files)
        seen = set()

        def read(raw):
            identifier = raw.decode().split()[-1]
            entry = self.tried()[identifier]
            self.assertEqual("interrupted", entry["reason"])
            self.assertEqual(1, entry["attempts"])
            seen.add(identifier)
            return self.read_file(raw)

        self.answer = read
        result, _ = self.night()
        self.assertEqual(2, result["files"]["read"])
        self.assertEqual({file["id"] for file in files}, seen)

    def test_a_file_that_ends_the_refresh_cannot_do_it_twice_in_a_row(self):
        self.add_files(file_entry(1))
        memory = self.root / pending_extraction.MEMORY

        def kill(raw):
            self.left_behind = memory.read_bytes()
            raise KilledError

        self.answer = kill
        with self.assertRaises(KilledError):
            self.night()
        # A killed program can't clean up any more.
        memory.write_bytes(self.left_behind)
        [entry] = self.tried().values()
        self.assertEqual("interrupted", entry["reason"])
        self.assertEqual(1, entry["attempts"])

        expected = self.without_files()
        result, _ = self.night(16)
        self.assertEqual("last_night_unused", result["files"]["stopped_by"])
        self.assertEqual(expected, result["bundle_id"])
        self.assertEqual([], self.requests)

        self.answer = self.read_file
        self.extent([120.0, 24.0])
        result, _ = self.night(17)
        self.assertEqual(1, result["files"]["read"])
        self.assertEqual(1, len(self.texts()))

    def test_texts_of_a_night_without_a_new_catalog_are_read_again(self):
        self.add_files(file_entry(1))
        with patch.object(candidate, "stage", side_effect=ValueError):
            result, _ = self.night()
        self.assertEqual("failed", result["status"])
        self.assertEqual(1, result["files"]["read"])

        result, _ = self.night(16)
        self.assertEqual("refreshed", result["status"])
        self.assertEqual("last_night_unused", result["files"]["stopped_by"])
        self.assertNotIn("next_step", result)
        self.assertEqual({}, self.texts())

        result, _ = self.night(17)
        self.assertEqual(1, result["files"]["read"])
        self.assertEqual(1, len(self.texts()))

    def test_the_new_text_of_an_old_file_can_miss_a_catalog(self):
        file = file_entry(1)
        self.add_files(file)
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        self.answer = lambda raw: report_of(raw, "A newer and longer text")
        with patch.object(candidate, "stage", side_effect=ValueError):
            result, _ = self.night(16)
        self.assertEqual("failed", result["status"])
        self.assertEqual(1, result["files"]["read"])
        # After a lost catalog, one night goes without files.
        self.night(17)
        result, _ = self.night(18)
        self.assertEqual(1, result["files"]["reread"])
        self.assertEqual({file["id"]: "A newer and longer text"}, self.texts())
        self.night(19)
        self.assertEqual([], self.requests)

    def test_a_replaced_file_never_shows_its_old_text_again(self):
        report, scan = file_entry(1), file_entry(2)
        self.add_files(report, scan)
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night(1)
        self.assertEqual({report["id"], scan["id"]}, self.texts().keys())
        for file in (report, scan):
            self.contents[file["url"]] = MetadataSourceError("timeout")
        self.night(2)
        self.night(3)
        self.contents |= {report["url"]: b"new report", scan["url"]: b"scan"}

        def answer(raw):
            if raw == b"scan":
                return report_of(raw, status="empty_text")
            return report_of(raw, "Another text")

        self.answer = answer
        with patch.object(candidate, "stage", side_effect=ValueError):
            self.night(10)
            self.night(11)
            self.contents[report["url"]] = MetadataSourceError("timeout")
            result, _ = self.night(12)
        self.assertEqual("failed", result["status"])
        self.night(13)
        self.assertEqual({}, self.texts())
        self.contents[report["url"]] = b"new report"
        self.night(19)
        self.assertEqual({report["id"]: "Another text"}, self.texts())
        self.night(20)
        self.assertEqual([], self.requests)

    def test_a_scan_is_asked_for_once_and_a_failed_file_three_times(self):
        scan, broken, stopped = map(file_entry, (1, 2, 3))
        blank = file_entry(4, format="CSV")
        self.add_files(scan, broken, stopped)
        self.add_files(blank)

        def answer(raw):
            if broken["id"].encode() in raw:
                raise TimeoutError
            if blank["id"].encode() in raw:
                # More than 10,000 blank rows
                kind = {"detected_mime": "text/csv", "text_truncated": True}
            else:
                # The reader ran out of time before it came to any text.
                late = stopped["id"].encode() in raw
                kind = {"may_require_ocr": True, "text_truncated": late}
            return report_of(raw, status="empty_text", **kind)

        self.answer = answer
        asked = {}
        for day in range(1, 13):
            self.night(day)
            for url, _ in self.requests[1:]:
                asked.setdefault(url, []).append(day)
        self.assertEqual(
            {
                blank["url"]: [1],
                scan["url"]: [1],
                broken["url"]: [1, 2, 9],
                stopped["url"]: [1, 2, 9],
            },
            asked,
        )
        for file in (blank, scan):
            self.assertEqual("empty", self.tried()[file["id"]]["status"])
        for file in (broken, stopped):
            entry = self.tried()[file["id"]]
            self.assertEqual("failed", entry["status"])
            self.assertEqual("reader-timeout", entry["reason"])
            self.assertEqual(3, entry["attempts"])

        scan["last_modified"] = "2026-12-20T00:00:00"
        self.night(13)
        self.assertEqual(scan["url"], self.requests[1][0])
        self.assertEqual(1, self.tried()[scan["id"]]["attempts"])


def test_the_reader_uses_the_live_pod_and_bounds_its_health_check():
    cluster = Mock()
    cluster.get.return_value = {
        "items": [
            {"metadata": {"deletionTimestamp": "old"}},
            {
                "metadata": {},
                "spec": {"containers": [{"image": "reader@sha256:abc"}]},
                "status": {"podIP": "192.0.2.12"},
            },
        ]
    }
    pod = reader.Reader(cluster)
    pod.wait()
    assert pod.image == "sha256:abc"
    assert pod.address == f"http://192.0.2.12:{reader.PORT}"
    assert cluster.call.call_args.kwargs["kubectl_timeout_margin"] == 5
    with (
        patch.object(reader.time, "monotonic", return_value=10),
        patch.object(pod, "_ask", return_value=b"{}") as ask,
    ):
        assert pod.answers()
        ask.assert_called_once_with("/healthz", 15, 100)


def test_a_failed_download_still_stops_the_reader(monkeypatch, tmp_path):
    key = private_text(tmp_path / "key", "a" * 64)
    cluster = refresh_cluster.Cluster(
        {"api_key": str(key), "kubeconfig": "test"}, 50
    )
    now = [0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    scales = []

    def call(command, **options):
        scales.append(json.loads(command[-1])["spec"]["replicas"])

    monkeypatch.setattr(subprocess, "run", call)
    with pytest.raises(OSError), reader.Reader(cluster):
        now[0] = 50
        raise OSError()
    assert scales == [1, 0]
    assert cluster.deadline == 50


def test_a_reader_that_sends_byte_by_byte_is_cut_off(monkeypatch):
    ends = queue.Queue()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            try:
                for byte in b"HTTP/1.1 200 OK\r\nX: " + b"y" * 1000:
                    self.wfile.write(bytes([byte]))
                    time.sleep(0.01)
            except OSError:
                ends.put("cut off")
            else:
                ends.put("sent to the end")

        def log_message(self, *_):
            pass

    monkeypatch.setattr(pending_extraction, "READ_SECONDS", 0.5)
    pod = reader.Reader(None)
    pod.address = f"http://pod:{reader.PORT}"
    # These tests may not open an Internet socket, so the Pod has a Unix one.
    # The empty path lets Linux choose a free address.
    with socketserver.UnixStreamServer("", Handler) as server:
        place = (socket.AF_UNIX, socket.SOCK_STREAM, 0, "")
        found = [(*place, server.server_address)]
        monkeypatch.setattr(socket, "getaddrinfo", lambda *_, **__: found)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with pytest.raises(MetadataSourceError):
            pod.read(b"%PDF", "PDF", "utf-8", time.monotonic() + 60)
        assert ends.get(timeout=60) == "cut off"
        server.shutdown()


@pytest.mark.parametrize(
    ("error", "cause", "source"),
    [
        (OSError("private"), "connection", True),
        (TimeoutError("private"), "timeout", True),
        (MetadataSourceError("", http_status=401), "refused", True),
        (MetadataSourceError("", http_status=403), "refused", True),
        (MetadataSourceError("", http_status=429), "refused", True),
        (MetadataSourceError("", http_status=500), "http", True),
        (MetadataSourceError("", http_status=404), "not-found", False),
        (MetadataSourceError("", http_status=410), "not-found", False),
        (MetadataSourceError("", http_status=414), "http", False),
        (MetadataSourceError("", http_status=307), "redirect", False),
        (InvalidURL("private"), "invalid-url", False),
    ],
)
def test_download_observations_and_source_failures(error, cause, source):
    entry = {}
    entry["reason"] = pending_extraction._download_failure(error, entry)
    assert entry["reason"] == cause
    assert pending_extraction._source_failure(entry) is source
    assert "private" not in json.dumps(entry)
