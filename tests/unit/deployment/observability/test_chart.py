"""Check the chart, runtime input contracts and filesystem policy offline."""

from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yaml


CHART = Path(__file__).resolve().parents[4] / "deploy/charts/observability"
HELM = shutil.which("helm")
KUBECONFORM = shutil.which("kubeconform")
spec = importlib.util.spec_from_file_location(
    "observability_disk", CHART / "files/disk.py"
)
disk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(disk)


def command(*argv, **kwargs):
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=45, **kwargs
    )


def render(*options):
    return command(
        HELM,
        "template",
        "fixture",
        str(CHART),
        "--kube-version",
        "1.34.0",
        "--namespace",
        "depositarai-shadow",
        *options,
    )


@unittest.skipUnless(HELM and KUBECONFORM, "offline Helm tools required")
class ChartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        result = render()
        if result.returncode:
            raise AssertionError(result.stderr)
        cls.manifest = result.stdout
        cls.items = list(yaml.safe_load_all(result.stdout))
        cls.files = next(
            item["data"] for item in cls.items if item["kind"] == "ConfigMap"
        )

    def test_strict_vendored_schemas(self):
        schema = CHART / "schemas/{{.ResourceKind}}{{.KindSuffix}}.json"
        result = command(
            KUBECONFORM,
            "-strict",
            "-summary",
            "-schema-location",
            str(schema),
            input=self.manifest,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Skipped: 0", result.stdout)

    def test_layers_retention_pins_and_volume_caps(self):
        claims = {}
        for item in self.items:
            if item["kind"] != "StatefulSet":
                continue
            state = item["spec"]
            role = state["template"]["metadata"]["labels"][
                "app.kubernetes.io/component"
            ]
            claim = state["volumeClaimTemplates"][0]["spec"]
            claims[role] = claim["resources"]["requests"]["storage"]
            self.assertEqual(
                state["persistentVolumeClaimRetentionPolicy"],
                {"whenDeleted": "Retain", "whenScaled": "Retain"},
            )
            args = state["template"]["spec"]["initContainers"][0]["args"]
            self.assertEqual(args[2] + "Gi", claims[role])
        self.assertEqual(
            claims,
            {
                "metrics": "16Gi",
                "qa": "24Gi",
                "access": "16Gi",
                "grafana": "2Gi",
            },
        )
        for name, hours in (("qa", 8760), ("access", 4320)):
            loki = yaml.safe_load(self.files[f"{name}.yaml"])
            self.assertEqual(
                loki["limits_config"]["retention_period"], f"{hours}h"
            )
            self.assertGreater(loki["limits_config"]["ingestion_rate_mb"], 0)
            self.assertTrue(loki["compactor"]["retention_enabled"])
        self.assertIn("--storage.tsdb.retention.time=0d", self.manifest)
        self.assertIn("--storage.tsdb.retention.size=", self.manifest)
        self.assertIn("imagePullPolicy: Never", self.manifest)

    def test_policy_values_override_and_invalid_inputs_fail(self):
        result = render(
            "--set",
            "qa.retentionDays=91,access.retentionDays=45,"
            "metrics.retentionDays=30",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("retention_period: 2184h", result.stdout)
        self.assertIn("retention_period: 1080h", result.stdout)
        self.assertIn("--storage.tsdb.retention.time=30d", result.stdout)
        for option in (
            "access.retentionDays=0",
            "geoip.sha256=bad",
            "qa.ingestionMiBPerSecond=4",
            "access.quotaGiB=2",
        ):
            with self.subTest(option=option):
                self.assertNotEqual(render("--set", option).returncode, 0)

    def test_dashboard_json_and_private_data_paths(self):
        for file in ("product.json", "country.json"):
            dashboard = json.loads(self.files[file])
            panels = dashboard["panels"]
            self.assertEqual(len({p["id"] for p in panels}), len(panels))
            for panel in panels:
                for target in panel["targets"]:
                    self.assertEqual(
                        target["datasource"]["uid"], "observability-metrics"
                    )
                    self.assertNotRegex(
                        target["expr"], r"client_ip|question_raw|session_id"
                    )
        self.assertIn(
            "depositar_country_requests_total", self.files["country.json"]
        )
        self.assertIn("observability-access", self.files["datasources.yaml"])
        collector = self.files["config.alloy"]
        self.assertIn('db = "/geoip/country.mmdb"', collector)
        self.assertIn('values = ["job", "event", "country"]', collector)
        self.assertNotIn("stage.output", collector)

    def test_optional_offline_configuration_validators(self):
        environ = {**os.environ, "POD_NAMESPACE": "depositarai-shadow"}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, content in self.files.items():
                (root / name).write_text(content, encoding="utf-8")
            tools = (
                ("promtool", "check", "config", str(root / "prometheus.yaml")),
                ("alloy", "validate", str(root / "config.alloy")),
                ("loki", "-verify-config", f"-config.file={root / 'qa.yaml'}"),
                (
                    "loki",
                    "-verify-config",
                    f"-config.file={root / 'access.yaml'}",
                ),
            )
            for tool, *argv in tools:
                executable = shutil.which(tool)
                if executable:
                    with self.subTest(validator=tool, argv=argv):
                        result = command(executable, *argv, env=environ)
                        self.assertEqual(
                            result.returncode, 0, result.stderr + result.stdout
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
