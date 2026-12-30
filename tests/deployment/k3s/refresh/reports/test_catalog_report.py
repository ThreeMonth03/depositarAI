"""The operator's report says the same as the page of each dataset."""

import csv
import json
import os
import subprocess
import sys
from collections import Counter
from http.client import HTTPException
from pathlib import Path
from unittest.mock import patch

from depositarai import private_io
from depositarai.api.conversation.dataset_check import check_dataset
from depositarai.api.shared.config import Settings
from depositarai.catalog import layout, resources
from depositarai.catalog.build.builder import build_bundle
from depositarai.catalog.bundle import CatalogBundle
from depositarai.operations.deployment.refresh import record, visibility
from depositarai.site import SITE
from depositarai.website_backend.dataset_page import _Page
from tests.metadata_sync.sync_fixture import dataset
from tests.support.described_datasets import COMPLETE, FILES, GAPS, RECORDS
from tests.website_backend.test_dataset_page import entries

from .test_file_problems import ReportFixture, save


class CatalogFixture(ReportFixture):
    command = "catalog-report"

    def setUp(self):
        super().setUp()
        # The list comes from the cluster, as for the command withdrawals.
        self.withdrawals = self.enterContext(
            patch.object(visibility, "run", return_value={"datasets": {}})
        )

    def catalog(self, *rows, files=None):
        source = self.root / "input.jsonl"
        source.write_text("".join(json.dumps(row) + "\n" for row in rows))
        built = build_bundle(source, self.cache, resource_context=files)
        self.active = {**self.catalog_identity(built), "slot": "first"}
        save(self.config, {"root": str(self.root), "seed": self.active})


class CatalogReport(CatalogFixture):
    def page(self, identifier):
        settings = Settings(
            "a" * 40,
            self.active["manifest"],
            Path(self.active["bundle_path"]),
            self.config,
        )
        check = check_dataset(settings, identifier).check
        return check, _Page("en", "/dataset/x").check(check).decode()

    def test_the_page_and_the_report_agree(self):
        self.catalog(*RECORDS, files=FILES)
        states = {
            "stated": "Given",
            "read": "Found by the site",
            "missing": "Missing",
        }
        counts, total = {}, 0
        for row in RECORDS:
            check, html = self.page(row["id"])
            total += check.score
            lines = self.report("--dataset", row["id"]).splitlines()
            self.assertTrue(lines[0].startswith(f"Dataset {row['id']} · "))
            self.assertIn(f"<strong>{check.score:g}</strong>", html)
            self.assertTrue(
                lines[0].endswith(
                    f"· {check.score:g} of 10 points · rules version 2"
                )
            )
            shown = entries(html)
            self.assertEqual(10, len(shown))
            for line, (name, entry) in zip(lines[1:], shown.items()):
                state, words, _ = entry
                counts.setdefault(name, Counter())[states[state]] += 1
                self.assertTrue(line.startswith(name.ljust(24)), line)
                rest = line[24:]
                self.assertTrue(rest.startswith(states[state]), line)
                value = rest[20:].rpartition(" (")[0] or rest[20:]
                self.assertIn(value, words)
                self.assertEqual(bool(value), words != "Not given", line)
            self.assertEqual(11, len(lines))
        table = list(csv.DictReader(self.report("--csv").splitlines()))
        self.assertEqual(list(counts), [row["Entry"] for row in table])
        for row in table:
            self.assertEqual("2", row["Rules version"])
            for state in states.values():
                self.assertEqual(
                    counts[row["Entry"]][state], int(row[state]), row
                )
        output = self.report()
        first = output.splitlines()[0]
        self.assertIn(f"3 datasets · {total / 3:.1f} of 10 points", first)
        self.assertTrue(first.endswith(" · rules version 2"), first)
        self.assertIn("Given", output)
        self.assertIn("Period 2 1 0 0", " ".join(output.split()))
        # One of them has only an author.
        self.assertIn(
            "Organization or author 3 0 0 0", " ".join(output.split())
        )
        gaps = self.report("--dataset", GAPS)
        self.assertRegex(gaps, r"or author +Given +Author: 陳範例\n")
        self.assertNotIn("範例", output)

    def test_hidden_characters_are_removed_from_an_author(self):
        author = "陳&#8238;範\x1b\u200b例&amp;#8238;"
        self.catalog(
            *(
                {**row, "author": author} if row["id"] == GAPS else row
                for row in RECORDS
            ),
            files=FILES,
        )
        report = self.report("--dataset", GAPS)
        self.assertRegex(report, r"or author +Given +Author: 陳範例\n")
        self.assertTrue(report.replace("\n", "").isprintable())

    def test_leave_out_withdrawn_datasets(self):
        self.catalog(*RECORDS, files=FILES)
        self.withdrawals.return_value = {"datasets": {COMPLETE: {}}}
        self.assertIn("2 datasets", self.report())
        self.assertIn("Licence,1,0,1,0,2", self.report("--csv"))
        self.report("--dataset", COMPLETE, code=1)
        self.assertIn("Dataset", self.report("--dataset", GAPS))
        config, action = self.withdrawals.call_args.args
        self.assertEqual("list", action)
        self.assertEqual(str(self.root), config["root"])
        self.withdrawals.return_value = {
            "datasets": {row["id"]: {} for row in RECORDS}
        }
        self.report("--csv", code=1)
        # Without the list, nobody knows which ones to leave out.
        for error in (
            subprocess.CalledProcessError(1, "kubectl"),
            HTTPException(),
            BlockingIOError(),
        ):
            self.withdrawals.side_effect = error
            self.report(code=1)

    def test_a_withdrawal_during_the_load_stays_out_of_the_report(self):
        self.catalog(*RECORDS, files=FILES)
        load = CatalogBundle.load

        def withdraw(*args, **kwargs):
            bundle = load(*args, **kwargs)
            self.withdrawals.return_value = {"datasets": {COMPLETE: {}}}
            return bundle

        with patch.object(CatalogBundle, "load", withdraw):
            self.report("--dataset", COMPLETE, code=1)

    def test_refuse_invalid_options_and_unknown_ids(self):
        identifier = "abcdef12-0000-4000-8000-000000000001"
        self.catalog(dataset(id=identifier, start_time="soon"))
        self.assertIn("Period,0,0,0,1,2", self.report("--csv"))
        self.assertIn(
            "Unreadable", self.report("--dataset", identifier.upper())
        )
        for identifier in ("", "private", dataset(2)["id"]):
            self.report("--dataset", identifier, code=1)
        for options in (
            ("--csv", "--dataset", dataset()["id"]),
            ("--csv", "--advertising"),
            ("--publisher", "x"),
        ):
            with self.assertRaises(SystemExit):
                self.report(*options)

    def test_launcher_reads_the_site_before_the_calendar(self):
        site = {**vars(SITE), "address": "https://example.test/library"}
        with patch.object(
            resources, "DATASET_URL_PREFIX", site["address"] + "/dataset/"
        ):
            self.catalog(dataset(title="Rain 2020", metadata_modified="2024"))
        env = {"SITE_NAMESPACE": "library", "DEPOSITAR_SITE": json.dumps(site)}
        config = {
            "root": str(self.root),
            "seed": self.active,
            "environment": env,
        }
        save(self.config, config)
        # A stand-in for the cluster must not load the catalog first.
        program = (
            "import sys, types; from depositarai.operations import cli; "
            "name = 'depositarai.operations.deployment.refresh.visibility'; "
            "sys.modules[name] = types.SimpleNamespace(LIST='list', "
            "run=lambda *_: {'datasets': {}}); cli.main(sys.argv[1:])"
        )
        output = subprocess.check_output(
            [sys.executable, "-B", "-c", program, self.command]
            + [str(self.config), "--csv"],
            text=True,
            env={**os.environ, "PYTHONPATH": "src"},
        )
        self.assertIn("Period,0,1,0,0,2", output)

    def test_say_why_there_is_no_report(self):
        self.catalog(*RECORDS, files=FILES)
        journal = self.root / record.STATE
        save(journal, {"active": self.active, "pending": {}})
        self.assertNotIn("dataset ID", self.report(code=1))
        for field in ("manifest", "bundle_id"):
            save(journal, {"active": {**self.active, field: "0" * 64}})
            self.report("--csv", code=1)
        save(journal, {"active": self.active})
        with private_io.locked_directory(self.root):
            self.assertIn("Refresh busy", self.report(code=1))
        source = Path(self.active["bundle_path"]) / layout.SOURCE_NAME
        source.chmod(0o600)
        source.write_bytes(b"broken")
        self.report("--dataset", COMPLETE, code=1)

    def test_a_bad_setting_is_not_a_missing_file(self):
        save(self.config, {"root": str(self.root), "seed": None})
        self.assertIn("dataset ID", self.report(code=1))
        save(self.config, {"root": None})
        self.assertIn("dataset ID", self.report(code=1))
        with patch.object(visibility, "run", side_effect=OSError):
            self.catalog(dataset())
            self.assertIn("dataset ID", self.report(code=1))

    def test_another_bundle_cannot_supply_the_download(self):
        self.catalog(dataset())
        active = {**self.active, "bundle_id": "0" * 64}
        with self.assertRaises(ValueError):
            visibility.catalog_bundle(active)

    def test_a_programming_error_is_not_a_problem_with_the_catalog(self):
        with patch.object(visibility, "run", side_effect=RuntimeError):
            self.catalog(dataset())
            with self.assertRaises(RuntimeError):
                self.report()
