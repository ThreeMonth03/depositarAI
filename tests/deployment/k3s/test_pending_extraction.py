"""The nightly refresh reads new files, and no file can harm the catalog.

The source, the reader and the cluster are stand-ins. The refresh, the build
of the catalog and the index code are the real ones.
"""

import gzip
import hashlib
import json
import os
import queue
import socket
import socketserver
import subprocess
import threading
import time
from contextlib import redirect_stderr
from datetime import date
from http.client import InvalidURL
from http.server import BaseHTTPRequestHandler
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from depositarai import private_io
from depositarai.catalog.build import normalize
from depositarai.catalog.errors import CatalogError
from depositarai.operations.catalog import chunks
from depositarai.operations.deployment.refresh import (
    candidate,
    reader,
    record,
    status,
)
from depositarai.operations.deployment.refresh import (
    cluster as refresh_cluster,
)
from depositarai.operations.documents import (
    extractor,
    file_turns,
    pending_extraction,
)
from depositarai.operations.metadata_sync import (
    evidence,
    storage,
    sync,
    transport,
)
from depositarai.operations.metadata_sync.errors import MetadataSourceError
from depositarai.operations.metadata_sync.profiles import ProfileSelection
from depositarai.site import SITE
from tests.deployment.k3s.refresh.stand_in_site import RefreshFixture
from tests.metadata_sync.fixtures import Response
from tests.metadata_sync.sync_fixture import dataset

READER_IP = "192.0.2.12"
ROBOTS = SITE.address + "/robots.txt"
IMAGE = "example/resource-extractor@sha256:" + "e" * 64


# Version 4 of the reader has written these two to files.json.
TOO_SLOW_FOR_VERSION_4 = {
    f"00000000-0000-4000-8000-00000000000{number}": {
        "attempts": 3,
        "day": "2026-12-09",
        "encoding": "utf-8",
        "fingerprint": fingerprint,
        "guessed": False,
        "reader_version": 4,
        "reason": "reader-timeout",
        "reread": False,
        "status": "failed",
        "tries": 3,
    }
    for number, fingerprint in (
        (
            1,
            "1426a05fc5424fd5ca4e26ef602f2bbb720d49343a515f4a8478446b0942ac08",
        ),
        (
            2,
            "ce5a7ee1b4e187244aeabcf322d63b6d5dd07ddfcd1bf71bcbb7d460bea4b613",
        ),
    )
}


class KilledError(BaseException):
    """Stands for a signal that ends the refresh at once."""


def file_entry(number, **changes):
    """Describe a file as the source does."""
    identifier = f"00000000-0000-4000-8000-{number:012x}"
    file_format = changes.get("format", "PDF")
    return {
        "id": identifier,
        "name": f"File {number}",
        "format": file_format,
        "url": f"{SITE.address}/dataset/d/resource/{identifier}/download/"
        f"{number}.{file_format.lower()}",
        "size": 1000,
        "last_modified": f"2026-12-14T00:00:00.{number:06d}",
        **changes,
    }


def report_of(raw, text="", columns=(), **changes):
    """Answer as the program in the reader does."""
    return {
        "schema_version": 1,
        "status": "ok",
        "detected_mime": "text/csv" if columns else "application/pdf",
        "input_sha256": hashlib.sha256(raw).hexdigest(),
        "columns": list(columns),
        "text": text,
        "text_truncated": False,
        "rows_observed": 1 if columns else None,
        "rows_complete": False,
        "may_require_ocr": False,
        **changes,
    }


class PendingExtractionFixture(RefreshFixture):
    # Room for 8 datasets a night. One of them changes at the source anyway.
    document_count = 200
    least = 0

    @classmethod
    def setUpClass(cls):
        cls.enterClassContext(cls.shared_seed())

    def setUp(self):
        super().setUp()
        self.cfg["files"] = {}
        self.use_patch(pending_extraction, "LEAST", self.least)
        self.robots = b"User-agent: *\nDisallow: /api/\nCrawl-delay: 10\n"
        self.contents = {}
        self.requests = []
        self.reads = []
        self.reader_deadlines = []
        self.reader_scales = []
        self.reader_starts = True
        # So many questions stay without an answer, because it starts again.
        self.reader_is_away = 0
        self.answer = self.read_file
        self.use_patch(transport, "read_page", self.read_page)
        self.use_patch(transport, "time", self.time)
        self.use_patch(sync, "time", self.time)
        self.use_patch(evidence, "time", self.time)
        self.use_patch(pending_extraction, "time", self.time)
        self.use_patch(reader, "time", self.time)
        self.use_patch(pending_extraction, "datetime", self.clock)
        self.clock.now.side_effect = lambda _: self.wall

    def add_files(self, *entries):
        """Publish one dataset with these files, and a content for each."""
        self.rows.append(dataset(1000 + len(self.rows), resources=[*entries]))
        for entry in entries:
            self.contents[entry["url"]] = b"content of " + entry["id"].encode()

    def read_page(self, request, deadline, *, kind, limit, received=None):
        self.assertIsNone(kind)
        if f"//{READER_IP}:" in request.full_url:
            return self.ask_reader(request, deadline)
        self.assertEqual(
            transport.USER_AGENT, request.get_header("User-agent")
        )
        self.assertGreater(deadline, self.tick)
        url = request.full_url
        self.requests.append((url, self.tick))
        content = self.robots if url == ROBOTS else self.contents[url]
        if isinstance(content, Exception):
            raise content
        self.assertLessEqual(len(content), limit)
        received.extend(content)
        return content

    def ask_reader(self, request, deadline):
        self.assertLessEqual(
            deadline, self.tick + pending_extraction.READ_SECONDS
        )
        if self.reader_is_away:
            self.reader_is_away -= 1
            raise OSError("connection refused")
        if request.full_url.endswith("/healthz"):
            return b"{}"
        self.reads.append(request.full_url.split("/read/")[1])
        self.reader_deadlines.append(deadline)
        answer = self.answer(request.data)
        return answer if type(answer) is bytes else json.dumps(answer).encode()

    def read_file(self, raw):
        return report_of(raw, "這份檔案談水溫。")

    def kube_call(self, verb, kind, *args, **options):
        if verb == "patch" and args[0] == reader.NAME:
            replicas = json.loads(args[-1])["spec"]["replicas"]
            self.reader_scales.append(replicas)
            return None
        if verb == "rollout" and args[0] == "deployment/" + reader.NAME:
            if not self.reader_starts:
                raise subprocess.CalledProcessError(1, "rollout")
            return None
        if kind == "pods" and args[1].endswith("component=" + reader.NAME):
            pod = {
                "metadata": {},
                "spec": {"containers": [{"image": IMAGE}]},
                "status": {"podIP": READER_IP},
            }
            old = {**pod, "metadata": {"deletionTimestamp": "2026-12-15"}}
            return {"items": [old, pod]}
        return super().kube_call(verb, kind, *args, **options)

    def night(self, day=15):
        """Run one night, and return its result and the log of problems."""
        self.set_window(day)
        self.requests.clear()
        self.reads.clear()
        errors = StringIO()
        with redirect_stderr(errors):
            _, result = self.run_cli("--record-scheduled-result")
        return result, errors.getvalue()

    def without_files(self):
        """Build the catalog that tonight has without the step."""
        root = self.root / "without"
        root.mkdir(mode=0o700, exist_ok=True)
        active = (
            self.state()["active"]
            if (self.root / record.STATE).exists()
            else self.cfg["seed"]
        )
        report = self.sync_bundle(
            storage.CatalogTarget(
                root,
                embedding_identity=chunks.embedding_identity(
                    self.cfg["embedding"]
                ),
            ),
            baseline=(active["bundle_path"], active["manifest"]),
            selection=ProfileSelection(carry_profiles=True),
        )
        return report["bundle_id"]

    def texts(self):
        """Return the texts in the catalog that the site uses now."""
        path = Path(self.state()["active"]["bundle_path"])
        with gzip.open(path / "resource-context.v1.jsonl.gz") as lines:
            return {
                item["context"]["resource_id"]: item["index_text"]
                for line in lines
                for item in json.loads(line)["resources"]
            }

    def tried(self):
        return json.loads(
            (self.root / pending_extraction.MEMORY).read_bytes()
        )["tried"]

    def last_run(self):
        return json.loads((self.root / "last-run.json").read_bytes())


class GoodNightTests(PendingExtractionFixture):
    def test_csv_layout_survives_the_next_catalog_without_file_values(self):
        table = file_entry(1, format="CSV")
        self.add_files(table)
        names = [f"field{i}" for i in range(40)]
        raw = ",".join(names) + "\n" + ("001," * 39 + "hidden\n") * 2
        self.contents[table["url"]] = raw.encode()
        facts = {
            "encoding": "utf-8",
            "separator": ",",
            "header_line": 1,
            "column_count": 40,
            "certain": True,
            "input_sha256": hashlib.sha256(raw.encode()).hexdigest(),
        }
        self.answer = lambda data: report_of(
            data, "hidden", names, csv_read=facts, rows_observed=2
        )
        self.night()
        self.add_files(file_entry(2))
        self.answer = self.read_file
        self.night(16)
        self.assertEqual(["PDF/utf-8/first_record"], self.reads)
        path = Path(self.state()["active"]["bundle_path"])
        with gzip.open(path / "resource-context.v1.jsonl.gz") as lines:
            entry = next(
                item
                for line in lines
                for item in json.loads(line)["resources"]
                if item["context"]["resource_id"] == table["id"]
            )
        self.assertEqual(facts["input_sha256"], entry["content_sha256"])
        context = entry["context"]
        self.assertEqual(names[:29] + names[-3:], context["columns"])
        self.assertEqual(
            [*range(1, 30), 38, 39, 40], context["csv_layout"]["positions"]
        )
        self.assertEqual(40, context["csv_layout"]["column_count"])
        self.assertTrue(context["csv_layout"]["certain"])
        self.assertNotIn("hidden", str(entry))
        self.assertNotIn("input_sha256", str(context))

    def test_a_new_file_is_in_the_catalog_after_the_next_refresh(self):
        pdf, table = file_entry(1), file_entry(2, format="CSV")
        self.add_files(pdf, table)
        self.contents[table["url"]] = "測站,水溫\nA,21\n".encode("cp950")
        self.answer = lambda raw: (
            report_of(raw, "這份檔案談<b>水溫</b>。\x07 Mail: a@example.org")
            if raw.startswith(b"content")
            else report_of(raw, "A 21", ["測站", "水溫"])
        )

        result, errors = self.night()

        self.assertEqual("refreshed", result["status"])
        texts = self.texts()
        self.assertEqual("測站 水溫", texts[table["id"]])
        self.assertIn("這份檔案談水溫。", texts[pdf["id"]])
        for stranger in ("<b>", "\x07", "a@example.org"):
            self.assertNotIn(stranger, texts[pdf["id"]])
        self.assertTrue(
            any("這份檔案談水溫" in text for text in self.embedding_inputs)
        )
        self.assertEqual(
            {
                "read": 2,
                "reread": 0,
                "kept": 0,
                "partial": 0,
                "time_cut": 0,
                "empty": 0,
                "unknown_columns": 0,
                "unreadable": 0,
                "failed": 0,
                "waiting": 0,
                "seconds": 30,
            },
            result["files"],
        )
        self.assertNotIn("next_step", result)
        self.assertEqual("", errors)
        # The file that changed last comes first.
        self.assertEqual(
            ["CSV/cp950/first_record", "PDF/utf-8/first_record"], self.reads
        )
        self.assertEqual([1, 0], self.reader_scales)
        self.assertEqual(
            {"read"}, {entry["status"] for entry in self.tried().values()}
        )

        result, _ = self.night(16)
        self.assertEqual("unchanged", result["status"], result)
        self.assertEqual([], self.requests)
        self.assertEqual(texts, self.texts())
        # The catalog of the site has both now.
        for entry in self.tried().values():
            self.assertEqual(
                file_turns.READER_VERSION, entry["reader_version"]
            )
        self.assertEqual("cp950", self.tried()[table["id"]]["encoding"])

    def test_the_source_gets_its_pause_and_one_request_at_a_time(self):
        self.add_files(file_entry(1), file_entry(2))
        self.robots = b"User-agent: *\nCrawl-delay: 25\n"
        started = self.tick
        self.night()
        urls, times = zip(*self.requests)
        self.assertEqual(ROBOTS, urls[0])
        self.assertEqual([10, 25, 25], self.pauses(started, times))

    def pauses(self, started, times):
        return [
            after - before for before, after in zip((started, *times), times)
        ]


class RereadTests(PendingExtractionFixture):
    document_count, least = 12, pending_extraction.LEAST

    def test_tentative_csv_gets_one_bounded_reread_and_a_better_line(self):
        table = file_entry(1, format="CSV")
        self.add_files(table)
        self.contents[table["url"]] = b"site,level\nsite,level\nA,1\nB,2\n"
        facts = {
            "encoding": "utf-8",
            "separator": ",",
            "column_count": 2,
            "header_line": 1,
            "certain": False,
            "input_sha256": hashlib.sha256(
                self.contents[table["url"]]
            ).hexdigest(),
        }
        self.answer = lambda raw: report_of(
            raw, columns=["site", "level"], csv_read=facts, rows_observed=2
        )
        with patch.object(file_turns, "READER_VERSION", 2):
            self.night()
        self.cfg["files"] = {"reread_per_night": 0}
        self.night(16)
        self.assertEqual([], self.requests)
        self.cfg["files"] = {"reread_per_night": 1}
        facts["header_line"] = 2
        result, _ = self.night(17)
        self.assertEqual(1, result["files"]["reread"])
        path = Path(self.state()["active"]["bundle_path"])
        with gzip.open(path / "resource-context.v1.jsonl.gz") as lines:
            layout = next(
                item["context"]["csv_layout"]
                for line in lines
                for item in json.loads(line)["resources"]
                if item["context"]["resource_id"] == table["id"]
            )
        self.assertEqual(2, layout["header_line"])
        self.night(18)
        self.assertEqual([], self.requests)

    def test_new_files_come_first_and_old_files_get_only_one_more_read(self):
        first, second = (file_entry(n, format="CSV") for n in (2, 3))
        self.add_files(first, second)
        self.answer = lambda raw: report_of(raw, columns=["Title"])
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        new = file_entry(1, format="CSV")
        self.rows[-1]["resources"].append(new)
        self.contents[new["url"]] = b"Title\nA\n"
        self.cfg["files"] = {"per_night": 2, "reread_per_night": 1}
        self.answer = lambda raw: report_of(
            raw,
            columns=["site", "temp"]
            if raw == self.contents[second["url"]]
            else ["Title"],
        )
        result, _ = self.night(16)
        self.assertEqual(
            [ROBOTS, new["url"], second["url"]],
            [url for url, _ in self.requests],
        )
        self.assertEqual(1, result["files"]["reread"])
        self.assertEqual("site temp", self.texts()[second["id"]])
        result, _ = self.night(17)
        self.assertEqual(1, result["files"]["reread"])
        self.assertEqual(
            [ROBOTS, first["url"]], [url for url, _ in self.requests]
        )
        self.night(18)
        self.assertEqual([], self.requests)

    def test_a_picture_after_a_cover_keeps_the_text_and_its_page_count(self):
        pdf = file_entry(1)
        self.add_files(pdf)
        self.answer = lambda raw: report_of(
            raw,
            "Cover only",
            page_count=2,
            pages_with_text=1,
            may_require_ocr=True,
        )
        result, _ = self.night()
        self.assertEqual(1, result["files"]["partial"])
        self.assertEqual("Cover only", self.texts()[pdf["id"]])
        self.assertEqual(2, self.tried()[pdf["id"]]["page_count"])
        self.assertTrue(self.tried()[pdf["id"]]["may_require_ocr"])
        self.night(16)
        self.assertEqual([], self.requests)

    def test_only_a_time_cut_marks_a_long_pdf_for_a_later_reader(self):
        first, second = file_entry(1), file_entry(2)
        self.add_files(first, second)

        def answer(raw):
            cut = raw == self.contents[first["url"]]
            fields = {"time_cut": True} if cut else {}
            return report_of(raw, "A" * 200, text_truncated=True, **fields)

        self.answer = answer
        result, _ = self.night()
        self.assertEqual(1, result["files"]["time_cut"])
        tried = self.tried()
        self.assertTrue(tried[first["id"]]["time_cut"])
        self.assertNotIn("time_cut", tried[second["id"]])
        self.night(16)
        self.assertEqual([], self.requests)
        with patch.dict(file_turns.NEWEST, PDF=6):
            self.night(17)
        self.assertEqual([ROBOTS, first["url"]], [u for u, _ in self.requests])

    def test_time_cut_counts_only_the_pdf_text_that_reaches_the_catalog(self):
        self.add_files(file_entry(1))
        self.answer = lambda raw: report_of(raw, "A" * 111)
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        old = self.texts()
        self.answer = lambda raw: report_of(
            raw, "B" * 50, text_truncated=True, time_cut=True
        )
        result, _ = self.night(16)
        self.assertEqual(old, self.texts())
        files = result["files"]
        self.assertEqual(1, files["kept"])
        self.assertEqual(0, files["read"])
        self.assertEqual(0, files["time_cut"])

    def test_rereads_keep_shorter_text_and_lost_columns(self):
        pdf, csv = file_entry(1), file_entry(2, format="CSV")
        self.add_files(pdf, csv)
        self.answer = lambda raw: (
            report_of(raw, "0123456789")
            if pdf["id"].encode() in raw
            else report_of(raw, columns=["A B C", "D"])
        )
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        old = self.texts()
        self.answer = lambda raw: (
            report_of(raw, "012345678")
            if pdf["id"].encode() in raw
            else report_of(raw, columns=["A much longer name"])
        )
        result, _ = self.night(16)
        self.assertEqual(old, self.texts())
        self.assertEqual(2, result["files"]["kept"])
        self.night(17)
        self.assertEqual([], self.requests)

    def test_replaced_files_lose_the_old_text_even_if_reading_fails(self):
        shorter, empty, protected, broken = files = [
            file_entry(n) for n in range(4)
        ]
        self.add_files(shorter, empty, protected)
        self.add_files(broken)
        self.cfg["files"] = {"reread_per_night": 4}
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        self.assertEqual(4, len(self.texts()))
        for file in files:
            self.contents[file["url"]] += b" corrected"

        def answer(raw):
            if raw == self.contents[shorter["url"]]:
                return report_of(raw, "水溫")
            if raw == self.contents[empty["url"]]:
                return report_of(
                    raw, status="empty_text", may_require_ocr=True
                )
            if raw == self.contents[protected["url"]]:
                return report_of(
                    raw, status="parse_error", password_required=True
                )
            raise TimeoutError

        self.answer = answer
        result, _ = self.night(16)
        self.assertEqual(0, result["files"]["kept"])
        self.assertEqual({shorter["id"]: "水溫"}, self.texts())
        tried = self.tried()
        self.assertEqual("empty", tried[empty["id"]]["status"])
        self.assertEqual("protected", tried[protected["id"]]["reason"])
        self.assertEqual("reader-timeout", tried[broken["id"]]["reason"])
        for file in files[1:]:
            self.assertNotIn("profile_sha256", tried[file["id"]])
        self.night(17)
        self.assertEqual({shorter["id"]: "水溫"}, self.texts())
        self.assertEqual(
            [ROBOTS, broken["url"]], [u for u, _ in self.requests]
        )

    def test_unchanged_reread_leaves_room_for_a_new_file(self):
        self.add_files(file_entry(1))
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        result, _ = self.night(16)
        self.assertEqual("unchanged", result["status"])
        self.assertEqual(1, result["files"]["kept"])
        new = file_entry(2)
        self.rows[-1]["resources"].append(new)
        self.contents[new["url"]] = b"content"
        result, _ = self.night(17)
        self.assertEqual(1, result["files"]["read"])
        self.assertEqual(2, len(self.texts()))

    def test_csv_without_known_columns_is_not_empty(self):
        table = file_entry(1, format="CSV")
        self.add_files(table)
        self.answer = lambda raw: report_of(
            raw, "Survey Alice Home", detected_mime="text/csv", rows_observed=3
        )
        result, _ = self.night()
        self.assertEqual(0, result["files"]["empty"])
        self.assertEqual(1, result["files"]["unknown_columns"])
        self.night(16)
        self.assertEqual([], self.requests)

    def test_a_bad_reread_keeps_the_old_text(self):
        pdf = file_entry(1)
        self.add_files(pdf)
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        old = self.texts()
        self.answer = lambda raw: report_of(
            raw, status="empty_text", may_require_ocr=True
        )
        result, _ = self.night(16)
        self.assertEqual(1, result["files"]["reread"])
        self.assertEqual(old, self.texts())
        self.night(17)
        self.assertEqual([], self.requests)

    def test_a_failed_reread_keeps_its_tries_with_a_reader_for_csv(self):
        # Version 5 changed nothing for a PDF that version 4 couldn't read.
        pdf = file_entry(1)
        self.add_files(pdf)
        self.answer = lambda raw: report_of(raw, "Cover")
        with patch.object(file_turns, "READER_VERSION", 3):
            self.night(1)

        def answer(raw):
            raise TimeoutError

        self.answer = answer
        with patch.object(file_turns, "READER_VERSION", 4):
            self.night(2)
            self.night(3)
        self.assertEqual(2, self.tried()[pdf["id"]]["tries"])
        self.night(10)
        self.assertEqual(3, self.tried()[pdf["id"]]["tries"])
        self.night(20)
        self.assertEqual([], self.requests)

    def test_scan_from_reader_one_gets_one_more_read(self):
        self.add_files(file_entry(1))
        self.answer = lambda raw: report_of(
            raw, status="empty_text", may_require_ocr=True
        )
        with patch.object(file_turns, "READER_VERSION", 1):
            self.night()
        self.cfg["files"] = {"reread_per_night": 0}
        self.night(16)
        self.assertEqual([], self.requests)
        self.cfg["files"] = {}
        result, _ = self.night(17)
        self.assertEqual(1, result["files"]["reread"])
        self.night(18)
        self.assertEqual([], self.requests)

    def test_pdf_parse_error_from_reader_four_gets_one_more_try(self):
        pdf = file_entry(1)
        self.add_files(pdf)
        failed_read = TOO_SLOW_FOR_VERSION_4[pdf["id"]] | {
            "attempts": 1,
            "status": "unreadable",
            "reason": "parse_error",
        }
        path = self.root / pending_extraction.MEMORY
        path.write_text(json.dumps({"tried": {pdf["id"]: failed_read}}))
        path.chmod(0o600)
        self.answer = Mock(side_effect=TimeoutError)
        result, _ = self.night()
        self.assertEqual(1, result["files"]["reread"])
        entry = self.tried()[pdf["id"]]
        self.assertEqual((3, 2), (entry["tries"], entry["attempts"]))
        self.night(24)
        self.assertEqual([], self.requests)

    def test_a_file_that_was_too_slow_for_version_4_gets_one_more_try(self):
        first, second = file_entry(1), file_entry(2)
        self.add_files(first)
        self.add_files(second)
        path = self.root / pending_extraction.MEMORY
        path.write_text(json.dumps({"tried": TOO_SLOW_FOR_VERSION_4}))
        path.chmod(0o600)

        def stopped(raw):
            raise TimeoutError

        self.answer = stopped
        self.cfg["files"] = {"reread_per_night": 0}
        self.night()
        self.assertEqual([], self.requests)
        self.cfg["files"] = {"reread_per_night": 1}
        asked = []
        for day in range(16, 28):
            self.night(day)
            asked += [(day, url) for url, _ in self.requests[1:]]
        self.assertEqual([(16, second["url"]), (17, first["url"])], asked)
        # A text that an earlier version found doesn't take this try away.
        old = TOO_SLOW_FOR_VERSION_4[first["id"]]
        text = {"context": {"format": "PDF"}, "index_text": "A" * 200}
        today = date(2026, 12, 15)
        self.assertIs(
            True,
            file_turns._priority(text, old, "PDF", old["fingerprint"], today),
        )
        for file in (first, second):
            entry = self.tried()[file["id"]]
            self.assertEqual("reader-timeout", entry["reason"])
            self.assertEqual((3, 4), (entry["tries"], entry["attempts"]))


class BadNightTests(PendingExtractionFixture):
    """The site gets the catalog that it would have had without the step."""

    def assert_nothing_happened(self, result, expected, stopped_by):
        self.assertEqual("refreshed", result["status"], result)
        self.assertEqual(expected, result["bundle_id"])
        self.assertEqual({}, self.texts())
        self.assertEqual(stopped_by, result["files"].get("stopped_by"))
        self.assertEqual(0, self.reader_scales[-1])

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

    def test_many_changes_at_the_source_leave_no_room_for_files(self):
        self.add_files(file_entry(1))
        for row in self.rows[1:8]:
            row["title"] += " (new)"
        expected = self.without_files()
        result, _ = self.night()
        self.assert_nothing_happened(result, expected, "many_changes")
        self.assertEqual([], self.requests)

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


def test_a_failed_download_still_stops_the_reader(monkeypatch, tmp_path):
    key = tmp_path / "key"
    key.write_text("a" * 64)
    key.chmod(0o600)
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


def test_the_last_stage_has_its_seconds_too(monkeypatch):
    clock = iter([0, 3, 10])
    monkeypatch.setattr(status.time, "monotonic", lambda: next(clock))
    progress = status.Progress()
    progress.stage = "commit"
    assert progress.details()["seconds"] == {"config": 3, "commit": 7}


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


def entries(*files):
    return {
        f"dataset-{number}": {entry["id"]: entry for entry in group}
        for number, group in enumerate(files)
    }


def names(due):
    return [file[2]["name"] for _, _, file in due]


@pytest.mark.parametrize(
    ("older", "newer", "renamed"),
    [
        ("08:00:00+08:00", "01:00:00Z", None),
        ("00:00:00Z", "00:00:00.1Z", None),
        ("00:00:00", "00:00:00.1Z", "invalid"),
        ("00:00:00Z", "00:00:01Z", "2026-12-14T08:00:00+08:00"),
    ],
)
def test_newest_instant_goes_first(older, newer, renamed):
    first = file_entry(
        1, last_modified="2026-12-14T" + older, metadata_modified=renamed
    )
    second = file_entry(2, last_modified="2026-12-14T" + newer)
    for files in (entries([first, second]), entries([first], [second])):
        due = file_turns.waiting(files, {}, {}, date(2026, 12, 15))
        assert names(due) == ["File 2", "File 1"]


def test_only_suspicious_column_names_need_another_read():
    today = date(2026, 12, 15)
    files = entries(
        [file_entry(n, format="CSV") for n in range(1, 4)],
        [file_entry(5), file_entry(6)],
        [file_entry(4, format="CSV")],
    )
    texts = {
        "dataset-0": [
            {
                "context": {
                    "resource_id": file_entry(n)["id"],
                    "format": "CSV",
                    "columns": columns,
                },
            }
            for n, columns in enumerate(
                (["site", "temp"], ["s i t e", "t e m p"], ["site", "temp"]),
                1,
            )
        ],
        "dataset-1": [
            {
                "context": {
                    "resource_id": file_entry(n)["id"],
                    "format": "PDF",
                },
                "index_text": "A" * 180,
            }
            for n in (5, 6)
        ],
    }
    tried = {}
    for n, signals in ((1, {"guessed": True}), (5, {"page_count": 2})):
        resource = file_entry(n, format="CSV" if n == 1 else "PDF")
        tried[resource["id"]] = {
            "fingerprint": file_turns.fingerprint(resource),
            "reader_version": 1,
            **signals,
        }
    due = file_turns.waiting(files, texts, tried, today)
    assert names(due) == ["File 4", "File 5", "File 2", "File 1"]


@pytest.mark.parametrize(
    ("version", "file_format", "certain", "again"),
    [
        (3, "CSV", True, True),
        (4, "CSV", True, None),
        (4, "CSV", False, True),
        (5, "CSV", False, None),
        (3, "PDF", None, True),
        (4, "PDF", None, None),
    ],
)
def test_reader_five_revisits_uncertain_csv_layouts(
    version, file_format, certain, again
):
    """Version 5 changed only the CSV files that no version was sure of."""
    assert file_turns.READER_VERSION == 5
    file = file_entry(1, format=file_format)
    tried = {
        "fingerprint": file_turns.fingerprint(file),
        "reader_version": version,
        "page_count": 1,
    }
    context = {"resource_id": file["id"], "format": file_format}
    if file_format == "CSV":
        context |= {
            "columns": ["site", "score"],
            "csv_layout": {"certain": certain},
        }
    texts = {"dataset-0": [{"context": context, "index_text": "A" * 60}]}
    due = file_turns.waiting(
        entries([file]), texts, {file["id"]: tried}, date(2026, 12, 15)
    )
    assert [priority[0] for priority, _, _ in due] == (
        [again] if again else []
    )


@pytest.mark.parametrize("reason", ["protected", "unsupported_format"])
def test_an_unreadable_pdf_waits_for_a_reader_of_pdfs(reason):
    for file_format, count in (("CSV", 1), ("PDF", 0)):
        file = file_entry(1, format=file_format)
        attempt = {
            "fingerprint": file_turns.fingerprint(file),
            "reader_version": 4,
            "status": "unreadable",
            "reason": reason,
            "tries": file_turns.NO_MORE_TRIES,
        }
        due = file_turns.waiting(
            entries([file]), {}, {file["id"]: attempt}, date(2026, 12, 15)
        )
        assert len(due) == count


def test_unknown_columns_from_reader_two_get_one_retry():
    table = file_entry(1, format="CSV")
    files = entries([table])
    attempt = {
        "fingerprint": file_turns.fingerprint(table),
        "reader_version": 2,
        "status": "unknown_columns",
        "tries": file_turns.NO_MORE_TRIES,
    }
    tried = {table["id"]: attempt}
    today = date(2026, 12, 15)
    due = file_turns.waiting(files, {}, tried, today)
    assert names(due) == ["File 1"]
    assert due[0][0][0] is True
    attempt["reader_version"] = file_turns.READER_VERSION
    assert not file_turns.waiting(files, {}, tried, today)


def test_csv_layout_evidence_precedes_text_length_for_the_same_bytes():
    def reading(names, line, certain):
        return {
            "content_sha256": "a" * 64,
            "index_text": " ".join(names),
            "context": {
                "format": "CSV",
                "columns": names,
                "csv_layout": {
                    "header_line": line,
                    "certain": certain,
                    "separator": ",",
                    "column_count": len(names),
                },
            },
        }

    old = reading(["Annual survey", "Preliminary", "Report"], 1, False)
    fixed = reading(["site", "level"], 2, True)
    keep = pending_extraction._keep_previous
    assert not keep(old, fixed)
    assert keep(fixed, old)
    assert not keep(old, reading(["site", "level"], 2, False))
    assert not keep(fixed, reading(["site", "level"], 2, False))
    assert keep(old, reading(["site", "level"], 1, False))
    assert keep(old, None)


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


def test_unread_files_precede_retries_without_reader_versions(tmp_path):
    old, newer, fresh, other = map(file_entry, (8, 9, 1, 2))
    files = entries([old, newer, fresh], [other])
    tried = {
        file["id"]: {
            "fingerprint": file_turns.fingerprint(file),
            "day": "2026-12-15",
            "tries": 1,
            "status": "failed",
        }
        for file in (old, newer)
    }
    path = tmp_path / "files.json"
    path.write_text(json.dumps({"tried": tried}))
    path.chmod(0o600)
    with pending_extraction._memory(tmp_path) as (memory, _):
        due = file_turns.waiting(
            files, {}, memory["tried"], date(2026, 12, 16)
        )
    assert names(due) == ["File 2", "File 1", "File 9", "File 8"]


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


def test_each_dataset_gets_its_turn_before_filling_its_room():
    today = date(2026, 12, 15)
    files = entries(
        [file_entry(number) for number in range(1, 6)],
        [file_entry(9), file_entry(6)],
        [file_entry(7, metadata_modified="2026-12-15T00:00:00")],
    )
    texts = {
        "dataset-0": [
            {
                "context": {
                    "resource_id": file_entry(1)["id"],
                    "format": "PDF",
                },
                "index_text": "A" * 200,
            },
        ]
    }
    due = file_turns.waiting(files, texts, {}, today)
    assert names(due) == [
        "File 7",
        "File 9",
        "File 6",
        "File 5",
        "File 4",
        "File 3",
        "File 2",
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
    ("content", "encoding"),
    [
        ("測站,水溫".encode(), "utf-8"),
        ("測站,水溫".encode("utf-8-sig"), "utf-8"),
        ("測站,水溫".encode("utf-16"), "utf-16"),
        ("測站,水溫".encode("cp950"), "cp950"),
    ],
)
def test_encodings_of_csv_files(content, encoding):
    assert pending_extraction._encoding(content, "CSV") == encoding
    assert pending_extraction._encoding(content, "PDF") == "utf-8"


def test_only_the_beginning_decides_the_encoding():
    limit = 2**24
    head = b"x" * (limit - 1)
    for rest in (b"x\xff", "水".encode() + b"\xff"):
        assert pending_extraction._encoding(head + rest, "CSV") == "utf-8"
    assert pending_extraction._encoding(head + b"\xff", "CSV") == "cp950"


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
