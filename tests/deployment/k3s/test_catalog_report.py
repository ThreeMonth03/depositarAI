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
from depositarai.operations.deployment.refresh import record, visibility
from depositarai.site import SITE
from depositarai.website_backend.dataset_page import _Page
from tests.deployment.k3s.test_file_problems import ReportFixture, save
from tests.metadata_sync.sync_fixture import dataset
from tests.support.described_datasets import COMPLETE, FILES, GAPS, RECORDS
from tests.website_backend.test_dataset_page import entries


class CatalogReport(ReportFixture):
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
        self.active = self.catalog_identity(built)
        save(self.config, {"root": str(self.root), "seed": self.active})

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
            "stated": "From the publisher",
            "read": "Found by the site",
            "missing": "Missing",
        }
        counts, total = {}, 0
        for row in RECORDS:
            check, html = self.page(row["id"])
            total += check.score
            lines = self.report("--dataset", row["id"]).splitlines()
            self.assertIn(f"<strong>{check.score:g}</strong>", html)
            self.assertTrue(
                lines[0].endswith(f"· {check.score:g} of 10 points")
            )
            shown = entries(html)
            self.assertEqual(10, len(shown))
            for line, (name, entry) in zip(lines[1:], shown.items()):
                state, words, _ = entry
                counts.setdefault(name, Counter())[states[state]] += 1
                self.assertTrue(line.startswith(name.ljust(13)), line)
                rest = line[13:]
                self.assertTrue(rest.startswith(states[state]), line)
                value = rest[20:].rpartition(" (")[0] or rest[20:]
                self.assertIn(value, words)
                self.assertEqual(bool(value), state != "missing", line)
            first = lines[11].removeprefix("Add first: ") if lines[11:] else ""
            self.assertEqual(bool(first), "Add “" in html)
            self.assertIn(f"Add “{first}” first" if first else "", html)
        table = list(csv.DictReader(self.report("--csv").splitlines()))
        self.assertEqual(list(counts), [row["Entry"] for row in table])
        for row in table:
            for state in states.values():
                self.assertEqual(
                    counts[row["Entry"]][state], int(row[state]), row
                )
        output = self.report()
        self.assertIn(f"3 datasets · {total / 3:.1f} of 10 points", output)
        self.assertNotIn("範例", output)

    def test_leave_out_withdrawn_datasets(self):
        self.catalog(*RECORDS, files=FILES)
        self.withdrawals.return_value = {"datasets": {COMPLETE: {}}}
        self.assertIn("2 datasets", self.report())
        self.assertIn("Licence,1,0,1,0", self.report("--csv"))
        self.report("--dataset", COMPLETE, code=1)
        self.assertIn("Dataset", self.report("--dataset", GAPS))
        config, action = self.withdrawals.call_args.args
        self.assertEqual("list", action)
        self.assertEqual(str(self.root), config["root"])
        # Without the list, nobody knows which ones to leave out.
        for error in (
            subprocess.CalledProcessError(1, "kubectl"),
            HTTPException(),
            BlockingIOError(),
        ):
            self.withdrawals.side_effect = error
            self.report(code=1)

    def test_refuse_invalid_options_and_unknown_ids(self):
        self.catalog(dataset())
        for identifier in ("", "private", dataset(2)["id"]):
            self.report("--dataset", identifier, code=1)
        for options in (
            ("--csv", "--dataset", dataset()["id"]),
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
        self.assertIn("Period,0,1,0,0", output)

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
