"""No program of the monitoring keeps data longer than the guide says."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from depositarai.operations.shared import kubernetes_yaml

from .chart import (
    CHART,
    POLICY,
    ROOT,
    RenderedChart,
    chart_files,
    disk,
    render,
)
from .mounts import workload
from .retention import (
    assert_grafana_retention,
    assert_loki_retention,
    assert_prometheus_retention,
)


class PolicyTests(unittest.TestCase):
    def test_documents_name_the_periods_of_the_chart(self):
        chart_doc = (CHART / "README.md").read_text()
        guide = ROOT / "docs/guide/operations/visitor-data.md"
        for period, layer in (
            ("13 months", "metrics"),
            ("1 year", "qa"),
            ("6 months", "access"),
        ):
            text = f"{period} ({POLICY[layer]} days)"
            self.assertIn(text, chart_doc)
            self.assertIn(text, guide.read_text())


class RetentionTests(RenderedChart):
    def test_grafana_cutover_removes_existing_rows(self):
        guide = CHART.parents[2] / "docs/guide/operations/visitor-data.md"
        sql = guide.read_text().split("<<'SQL'\n", 1)[1].split("\nSQL", 1)[0]
        tables = (
            "query_history_details",
            "query_history_star",
            "query_history",
            "dashboard_snapshot",
            "dashboard",
        )
        with closing(sqlite3.connect(":memory:")) as database:
            for table in tables:
                database.execute(f"CREATE TABLE {table} (id INTEGER)")
                database.execute(
                    # The table names are the fixed ones above.
                    f"INSERT INTO {table} VALUES (1)"  # noqa: S608
                )
            database.executescript(sql)
            counts = [
                database.execute(
                    # The table names are the fixed ones above.
                    f"SELECT count(*) FROM {table}"  # noqa: S608
                ).fetchone()[0]
                for table in tables
            ]
        self.assertEqual(counts, [0, 0, 0, 0, 1])

    def test_effective_prometheus_retention(self):
        assert_prometheus_retention(self, self.items, "13926MB")

    def test_effective_loki_retention_for_each_tenant(self):
        for layer in ("qa", "access"):
            with self.subTest(layer=layer):
                assert_loki_retention(self, self.items, layer)

    def test_effective_grafana_retention(self):
        assert_grafana_retention(self, self.items)

    def test_grafana_annotation_age_respects_shorter_access_retention(self):
        result = render("--set", "access.retentionDays=3")
        self.assertEqual(result.returncode, 0, result.stderr)
        assert_grafana_retention(
            self, list(kubernetes_yaml.objects(result.stdout)), "3d"
        )

    def test_retention_gate_rejects_runtime_flag_mutations(self):
        items = deepcopy(self.items)
        _, access = workload(items, "access")
        access["args"].append("-compactor.retention-enabled=false")
        with self.assertRaisesRegex(AssertionError, "unexpected runtime args"):
            assert_loki_retention(self, items, "access")

        _, metrics = workload(items, "metrics")
        metrics["args"].append("--storage.tsdb.retention.time=0s")
        with self.assertRaisesRegex(AssertionError, "unexpected runtime args"):
            assert_prometheus_retention(self, items, "13926MB")

    def test_retention_gate_reads_selected_config(self):
        items = deepcopy(self.items)
        _, access = workload(items, "access")
        access["args"][0] = "-config.file=/etc/obs/qa.yaml"
        with self.assertRaisesRegex(AssertionError, "8760h.*4320h"):
            assert_loki_retention(self, items, "access")

    def test_retention_gate_rejects_disabled_tenant_retention(self):
        with patch.object(disk, "current_policy", return_value=0):
            with self.assertRaisesRegex(AssertionError, "0h.*4320h"):
                assert_loki_retention(self, self.items, "access")

    def test_retention_gate_rejects_stream_retention_overrides(self):
        stream = [
            {"selector": '{job="public-edge"}', "priority": 1, "period": "0s"}
        ]

        items = deepcopy(self.items)
        files = chart_files(items)
        config = yaml.safe_load(files["access.yaml"])
        config["limits_config"]["retention_stream"] = stream
        files["access.yaml"] = yaml.safe_dump(config)
        with self.assertRaisesRegex(AssertionError, "global stream retention"):
            assert_loki_retention(self, items, "access")

        policy = disk.policy

        def write_stream_override(file, hours):
            policy(file, hours)
            config = yaml.safe_load(file.read_text())
            config["overrides"]["fake"]["retention_stream"] = stream
            file.write_text(yaml.safe_dump(config))

        with patch.object(disk, "policy", side_effect=write_stream_override):
            with self.assertRaisesRegex(
                AssertionError, "tenant stream retention"
            ):
                assert_loki_retention(self, self.items, "access")

    def test_policy_values_override_and_invalid_inputs_fail(self):
        result = render(
            "--set",
            "questionLogs.retentionDays=91,access.retentionDays=45,"
            "metrics.retentionDays=30",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("retention_period: 2184h", result.stdout)
        self.assertIn("retention_period: 1080h", result.stdout)
        self.assertIn("time: 30d", result.stdout)
        for layer, days in POLICY.items():
            if layer == "qa":
                layer = "questionLogs"
            for invalid in (0, days + 1):
                with self.subTest(layer=layer, days=invalid):
                    result = render(
                        "--set", f"{layer}.retentionDays={invalid}"
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"{layer}.retentionDays", result.stderr)
        for option in (
            "collectCountry=true,geoip.claimName=",
            "collectCountry=true,geoip.sha256=bad",
            "collectCountry=true,geoip.edition=bad",
            "questionLogs.ingestionMiBPerSecond=4",
            "access.quotaGiB=2",
        ):
            with self.subTest(option=option):
                self.assertNotEqual(render("--set", option).returncode, 0)


def test_question_logs_keep_the_old_volume_and_retention():
    options = "retentionDays=91,questionLogs.quotaGiB=32"
    result = render("--set", f"questionLogs.{options}")
    assert result.returncode == 0, result.stderr
    rows = list(kubernetes_yaml.objects(result.stdout))
    assert "retention_period: 2184h" in chart_files(rows)["qa.yaml"]
    assert "32Gi" in result.stdout
    old = render("--set", "qa.retentionDays=91,qa.quotaGiB=32")
    assert old.stdout == result.stdout
    conflict = render(
        "--set", "qa.retentionDays=91,questionLogs.retentionDays=90"
    )
    assert conflict.returncode != 0
    assert "qa.retentionDays and questionLogs.retentionDays disagree" in (
        conflict.stderr
    )


class DiskTests(unittest.TestCase):
    def test_digest_and_hard_volume_limit(self):
        fixture = b"synthetic db for verification only"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "country.mmdb"
            path.write_bytes(fixture)
            disk.verify_database(path, sha256(fixture).hexdigest())
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                disk.verify_database(path, "a" * 64)
            stats = SimpleNamespace(f_frsize=4096, f_blocks=1024, f_bavail=512)
            with patch.object(disk.os, "statvfs", return_value=stats):
                self.assertEqual(disk.usage(path, 4096 * 1024), 0.5)
                with self.assertRaisesRegex(ValueError, "storage budget"):
                    disk.usage(path, 4096 * 1023)

    def test_pressure_compaction_cutoffs_are_bounded_and_recover(self):
        self.assertEqual(disk.next_retention(8760, 8760, 0.75), 4380)
        self.assertEqual(disk.next_retention(8760, 4380, 0.65), 4380)
        self.assertEqual(disk.next_retention(8760, 24, 0.99), 24)
        self.assertEqual(disk.next_retention(8760, 4380, 0.45), 8760)
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "overrides.yaml"
            disk.policy(file, 4380)
            value = yaml.safe_load(file.read_text())
            self.assertEqual(
                value["overrides"]["fake"]["retention_period"], "4380h"
            )
            self.assertEqual(disk.current_policy(file, 2160), 2160)
