"""The operator sees only observations about the saved catalog."""

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from depositarai import private_io
from depositarai.operations import cli
from depositarai.operations.deployment.refresh import record
from depositarai.operations.documents import file_turns, pending_extraction
from depositarai.operations.metadata_sync import transport
from depositarai.site import SITE
from tests.deployment.k3s.refresh.files.stand_in_reader import file_entry
from tests.metadata_sync.sync_fixture import SyncFixture, dataset
from tests.support.private_files import private_text


def save(path: Path, data):
    private_text(path, json.dumps(data))


def attempt(file, status="failed", **changes):
    return {
        "fingerprint": file_turns.fingerprint(file),
        "day": "2026-12-15",
        "tries": 3,
        "status": status,
        **changes,
    }


class ReportFixture(SyncFixture):
    command = "file-problems"

    def setUp(self):
        super().setUp()
        self.config = self.root / record.SETTINGS
        # These commands name the site of their settings in the environment.
        # A later test in the same process must not find it there.
        self.enterContext(patch.dict(os.environ))

    def catalog_identity(self, built):
        return {
            "bundle_path": built["bundle_path"],
            "manifest": built["manifest_sha256"],
            "bundle_id": built["bundle_id"],
        }

    def report(self, *options, code=0):
        out, err = io.StringIO(), io.StringIO()
        with (
            # The command sets the names of the site for its process.
            patch.dict(os.environ),
            patch.object(transport, "read_page", side_effect=AssertionError),
            patch("sys.stdout", out),
            patch("sys.stderr", err),
            patch("sys.argv", ["depositarai"]),
        ):
            result = cli.main([self.command, str(self.config), *options])
        self.assertEqual(code, result)
        output, errors = out.getvalue(), err.getvalue()
        if code:
            self.assertEqual("", output)
            self.assertTrue(errors)
            self.assertNotIn(str(self.root), errors)
            return errors
        self.assertEqual("", errors)
        return json.loads(output) if "--json" in options else output

    def launch(self, *options):
        command = [sys.executable, "-I", "-B", "scripts/depositarai.py"]
        return subprocess.check_output(
            [*command, self.command, str(self.config), *options], text=True
        )


class FileProblems(ReportFixture):
    def setUp(self):
        super().setUp()
        self.memory = self.root / pending_extraction.MEMORY

    def catalog(self, *rows):
        self.rows = list(rows)
        save(self.config, {"root": str(self.root), "files": {}})
        save(
            self.root / record.STATE,
            {"active": self.catalog_identity(self.sync())},
        )

    def test_refresh_off_keeps_saved_attempts(self):
        file = file_entry(1)
        self.catalog(dataset(resources=[file]))
        save(self.config, {"root": str(self.root)})
        save(self.memory, {"tried": {file["id"]: attempt(file)}})
        report = self.report("--cause", "failed", "--json")
        self.assertFalse(report["reading_enabled"])
        row = report["publishers"][0]["files"][0]
        self.assertEqual(3, row["attempts"])
        self.assertIn("File reading is off", self.report())
        self.assertIn("--cause failed", self.report())

    def test_missing_history_cannot_claim_a_clean_night(self):
        self.catalog(dataset())
        self.assertIn("files.json", self.report())
        self.assertNotIn("No problems found", self.report())
        report = self.report("--json")
        self.assertFalse(report["has_attempts_file"])
        self.assertEqual(record.STATE, report["catalog_source"])
        active = json.loads((self.root / record.STATE).read_bytes())["active"]
        self.assertEqual(active["manifest"], report["catalog_manifest_sha256"])
        self.config.unlink()
        self.assertIn("refresh-settings.json", self.report(code=1))

    def test_disabled_reading_reports_only_saved_evidence(self):
        file = file_entry(1)
        self.catalog(dataset(resources=[file]))
        config = json.loads(self.config.read_bytes())
        save(self.config, {**config, "files": {"per_night": 0}})
        self.assertFalse(self.report("--json")["reading_enabled"])
        self.assertIn("File reading is off", self.report())
        self.assertNotIn("No problems found", self.report())
        self.assertNotIn("--cause", self.report())
        save(self.memory, {"tried": {file["id"]: attempt(file, "empty")}})
        report = self.report("--cause", "empty", "--json")
        self.assertFalse(report["reading_enabled"])
        self.assertEqual(1, report["causes"][0]["files"])
        self.assertIn("File 1", self.report("--cause", "empty"))

    def test_each_cause_counts_files_and_groups_by_publisher(self):
        cases = [
            ("not-found", 404),
            ("not-found", 410),
            ("refused", 403),
            ("refused", 429),
            ("http", 503),
            ("redirect", 302),
            ("invalid-url", None),
            ("timeout", None),
            ("connection", None),
            ("headers", None),
            ("size", None),
            ("download", None),
            ("reader", None),
            ("reader-timeout", None),
            ("interrupted", None),
            ("protected", None),
            ("unsupported_format", None),
            ("parse_error", None),
        ]
        files = [file_entry(i) for i in range(len(cases))]
        extra = file_entry(90)
        self.catalog(
            dataset(1, organization={"title": "Water"}, resources=files),
            dataset(2, organization={"title": "Water"}, resources=[extra]),
            dataset(
                3, organization={"title": "Parks"}, resources=[file_entry(91)]
            ),
        )
        tried = {}
        for file, (cause, status) in zip(files, cases, strict=True):
            state = (
                "unreadable"
                if cause in {"protected", "unsupported_format", "parse_error"}
                else "failed"
            )
            entry = attempt(file, state, reason=cause, attempts=1)
            if status:
                entry["http_status"] = status
            tried[file["id"]] = entry
        tried[extra["id"]] = attempt(
            extra, reason="not-found", http_status=404
        )
        other = self.rows[2]["resources"][0]
        tried[other["id"]] = attempt(
            other, reason="not-found", http_status=410
        )
        save(self.memory, {"tried": tried})
        summary = self.report("--json")["causes"]
        counts = {row["cause"]: row["files"] for row in summary}
        self.assertEqual(4, counts["not-found"])
        self.assertEqual(2, counts["refused"])
        self.assertEqual(set(counts), {cause for cause, _ in cases})
        lines = self.report().splitlines()
        self.assertEqual(len(counts) + 1, len(lines))
        self.assertIn("file-problems CONFIG --cause not-found", lines[-1])
        groups = self.report("--cause", "not-found", "--json")["publishers"]
        self.assertEqual(["Parks", "Water"], [g["publisher"] for g in groups])
        self.assertEqual(3, len(groups[1]["files"]))
        first = groups[1]["files"][0]
        self.assertEqual("Dataset 1", first["dataset"])
        self.assertEqual(SITE.address + "/dataset/dataset-1", first["url"])
        self.assertEqual("File 0", first["file"])
        self.assertEqual("2026-12-15", first["last_try"])
        self.assertEqual(1, first["attempts"])
        self.assertEqual(404, first["http_status"])
        text = self.report("--cause", "refused")
        self.assertNotIn("--cause", text)
        self.assertIn("403", text)
        self.assertIn("429", text)
        self.assertNotIn("broken", text.lower())
        self.assertNotIn("File 0", text)

    def test_an_older_http_observation_can_still_show_a_redirect(self):
        file = file_entry(1)
        self.catalog(dataset(resources=[file]))
        old = attempt(file, reason="http", http_status=302)
        save(self.memory, {"tried": {file["id"]: old}})
        report = self.report("--cause", "redirect", "--json")
        row = report["publishers"][0]["files"][0]
        self.assertEqual(302, row["http_status"])

    def test_only_partly_read_pdfs_are_listed_as_partial(self):
        cover, full, scan, old = files = [file_entry(i) for i in range(4)]
        self.catalog(dataset(resources=files))
        tried = {
            cover["id"]: attempt(
                cover, "read", page_count=3, may_require_ocr=True
            ),
            full["id"]: attempt(
                full, "read", page_count=2, may_require_ocr=False
            ),
            scan["id"]: attempt(
                scan, "empty", page_count=2, may_require_ocr=True
            ),
            old["id"]: attempt(old, "read"),
        }
        save(self.memory, {"tried": tried})
        summary = self.report("--json")["causes"]
        self.assertEqual(
            {"partial": 1, "empty": 1},
            {row["cause"]: row["files"] for row in summary},
        )
        groups = self.report("--cause", "partial", "--json")["publishers"]
        self.assertEqual(
            ["File 0"], [row["file"] for row in groups[0]["files"]]
        )

    def test_older_results_and_changed_versions(self):
        files = [file_entry(i) for i in range(6)]
        self.catalog(dataset(resources=files))
        tried = {
            file["id"]: attempt(file, status)
            for file, status in zip(
                files,
                [
                    "read",
                    "empty",
                    "unknown_columns",
                    "unreadable",
                    "failed",
                    "failed",
                ],
                strict=True,
            )
        }
        tried[files[-1]["id"]]["fingerprint"] = "a" * 64
        save(self.memory, {"tried": tried})
        self.assertIsNone(
            self.report("--cause", "empty", "--json")["publishers"][0][
                "files"
            ][0]["attempts"]
        )
        self.assertEqual(
            3,
            self.report("--cause", "failed", "--json")["publishers"][0][
                "files"
            ][0]["attempts"],
        )
        self.assertNotIn("File 5", self.report("--cause", "failed"))
        self.assertNotIn(
            "read", {c["cause"] for c in self.report("--json")["causes"]}
        )

    def test_addresses_without_a_download(self):
        urls = [
            "https://example.org/a%2525b.pdf?secret=redacted",
            "https://example.org:99999/a",
            "https://[invalid/a",
            "https://example.org/one file.pdf",
            "https://example.org/%E6%B0%B4.csv",
            "https://example.org/login",
            "https://user@invalid/file.csv",
            "https://example.org/a\b.csv",
        ]
        files = [file_entry(i, url=url) for i, url in enumerate(urls)]
        self.catalog(dataset(resources=files))
        data = self.report("--cause", "address", "--json")
        rows = data["publishers"][0]["files"]
        self.assertEqual(
            ["File 0", "File 1", "File 2", "File 6", "File 7"],
            [row["file"] for row in rows],
        )
        self.assertIsNone(rows[0]["last_try"])
        self.assertNotIn("secret", json.dumps(data))
        self.assertFalse(self.memory.exists())

    def test_seed_uses_the_configured_portal_and_pending_refuses(self):
        self.catalog(dataset(resources=[file_entry(1, url="https://")]))
        journal = self.root / record.STATE
        seed = json.loads(journal.read_bytes())["active"]
        journal.unlink()
        site = {**vars(SITE), "address": "https://example.org/library"}
        save(
            self.config,
            {
                "root": str(self.root),
                "seed": seed,
                "environment": {
                    "SITE_NAMESPACE": "library",
                    "DEPOSITAR_SITE": json.dumps(site),
                },
            },
        )
        out = self.launch("--cause", "address")
        self.assertIn("https://example.org/library/dataset/dataset-1", out)
        save(self.config, {"root": str(self.root), "seed": seed})
        self.assertEqual("seed", self.report("--json")["catalog_source"])
        for config in (
            {"root": ".", "seed": seed},
            {"root": str(self.root), "seed": {**seed, "slot": "invalid"}},
            {"root": str(self.root), "seed": None},
        ):
            save(self.config, config)
            self.report(code=1)
        save(self.config, {"root": str(self.root), "seed": seed})
        save(journal, {"active": seed, "pending": {}})
        for options in ((), ("--json",)):
            error = self.report(*options, code=1)
            self.assertIn("recovery.md#finish-an-interrupted-refresh", error)
            self.assertNotIn("Check access", error)

    def test_publisher_copy_uses_only_public_labels(self):
        file = file_entry(1, name="Data\n\x1b[2J")
        self.catalog(dataset(title="River\nStudy", resources=[file]))
        save(self.memory, {"tried": {file["id"]: attempt(file, "empty")}})
        text = self.report("--cause", "empty")
        self.assertIn("River Study", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn(file["url"], text)
        self.assertIn("Attempts unknown", text)
        self.assertIn("2026-12-15 UTC", text)
        self.assertIn("Publisher unknown", text)

    def test_corrupt_observations_never_become_publisher_claims(self):
        file = file_entry(1)
        self.catalog(dataset(resources=[file]))
        for changes in (
            {"status": "read", "reason": "not-found", "http_status": 404},
            {"reason": "not-found", "http_status": 429},
            {"http_status": "private"},
            {"fingerprint": "private"},
            {"attempts": True},
            {"status": "read", "may_require_ocr": "private"},
            {"day": "2026-02-30"},
        ):
            with self.subTest(changes=changes):
                save(
                    self.memory,
                    {"tried": {file["id"]: attempt(file, **changes)}},
                )
                self.assertNotIn("private", self.report("--json", code=1))

    def test_no_repair_or_output_when_busy_damaged_or_unreadable(self):
        self.catalog(dataset())
        save(self.memory, {"tried": {}})
        with private_io.locked_directory(self.root):
            self.report(code=1)
        with patch("os.geteuid", return_value=self.root.stat().st_uid + 1):
            self.report(code=1)
        for raw in (b"{", b'{"tried": {"x": {}}}', b'{"tried": []}'):
            self.memory.write_bytes(raw)
            self.report(code=1)
            self.assertEqual(raw, self.memory.read_bytes())
            self.assertFalse(self.memory.with_suffix(".json.damaged").exists())
        save(self.memory, {"tried": {}})
        self.memory.chmod(0o644)
        self.report(code=1)
