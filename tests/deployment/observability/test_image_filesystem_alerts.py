"""Evaluate Grafana's mounted rules against synthetic filesystem readings."""

import shutil
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import yaml

from depositarai.operations.shared import kubernetes_yaml
from tests.deployment.observability.test_chart import (
    CHART,
    HELM,
    command,
    render,
    workload,
)

PROMTOOL = shutil.which("promtool")
SPEC = spec_from_loader(
    "image_filesystem",
    SourceFileLoader(
        "image_filesystem", str(CHART / "files/image-filesystem.py")
    ),
)
image_filesystem = module_from_spec(SPEC)
SPEC.loader.exec_module(image_filesystem)


def reading(available):
    return SimpleNamespace(
        f_blocks=1000,
        f_bavail=available,
        f_bfree=900,
        f_frsize=1_000_000_000,
        f_files=0,
        f_favail=0,
    )


class ImageFilesystemGuardTests(unittest.TestCase):
    def test_inode_pressure_uses_available_slots_only_if_total_known(self):
        fs = reading(900)
        fs.f_files, fs.f_favail, fs.f_ffree = 100, 5, 60
        with patch.object(image_filesystem.os, "statvfs", return_value=fs):
            sample = image_filesystem.metrics(Path(), "fixture-node")
            self.assertIn(
                b"depositar_image_filesystem_inodes_used_percent"
                b'{node="fixture-node"} 95.0\n',
                sample,
            )
            fs.f_files = 0
            self.assertNotIn(
                b"inodes", image_filesystem.metrics(Path(), "fixture-node")
            )

    def test_both_thresholds_consider_inodes(self):
        rules = yaml.safe_load(
            (CHART / "files/image-filesystem-alerts.yaml").read_text()
        )["groups"][0]["rules"]
        for rule, limit in zip(rules, (75, 80), strict=True):
            expr = rule["data"][0]["model"]["expr"]
            self.assertIn(
                "depositar_image_filesystem_inodes_used_percent "
                f">= bool {limit}",
                expr,
            )

    def test_blocks_at_eighty_percent_and_prints_the_measured_usage(self):
        for available, code, usage in ((201, 0, "79.9%"), (200, 1, "80.0%")):
            with self.subTest(available=available):
                with (
                    patch.object(
                        image_filesystem.os,
                        "statvfs",
                        return_value=reading(available),
                    ),
                    patch("sys.argv", ["image-filesystem.py", "check", "."]),
                    redirect_stdout(StringIO()) as output,
                ):
                    self.assertEqual(image_filesystem.main(), code)
                self.assertIn(usage, output.getvalue())

    def test_release_needs_twelve_gb_below_the_limit(self):
        for free, code in ((212, 1), (213, 0)):
            with (
                patch.object(
                    image_filesystem.os, "statvfs", return_value=reading(free)
                ),
                patch("sys.argv", ["image-filesystem.py", "reserve", "."]),
                redirect_stdout(StringIO()),
                redirect_stderr(StringIO()) as error,
            ):
                self.assertEqual(image_filesystem.main(), code)
                if code:
                    self.assertIn("1 byte", error.getvalue())
                    self.assertIn("Make room", error.getvalue())

    def test_measurement_failure_blocks_the_release(self):
        with (
            patch.object(image_filesystem.os, "statvfs", side_effect=OSError),
            patch("sys.argv", ["image-filesystem.py", "check", "."]),
            redirect_stderr(StringIO()) as output,
        ):
            self.assertEqual(image_filesystem.main(), 1)
        self.assertIn("Cannot measure image filesystem", output.getvalue())

    def test_both_release_boundaries_check_fresh_usage_before_exec(self):
        for release_argv in (
            ["fixture-import", "image"],
            ["fixture-helm", "apply"],
        ):
            with (
                self.subTest(command=release_argv),
                patch.object(
                    image_filesystem.os,
                    "statvfs",
                    side_effect=[reading(200), OSError, reading(201)],
                ) as statvfs,
                patch.object(
                    image_filesystem.os, "execvp", side_effect=SystemExit(7)
                ) as exec_command,
                patch(
                    "sys.argv",
                    ["image-filesystem.py", "guard", ".", *release_argv],
                ),
                redirect_stdout(StringIO()) as output,
                redirect_stderr(StringIO()),
            ):
                self.assertEqual(image_filesystem.main(), 1)
                self.assertEqual(image_filesystem.main(), 1)
                exec_command.assert_not_called()
                with self.assertRaises(SystemExit) as called:
                    image_filesystem.main()
                self.assertEqual(called.exception.code, 7)
                exec_command.assert_called_once_with(
                    release_argv[0], release_argv
                )
                self.assertEqual(statvfs.call_count, 3)
                self.assertIn("80.0%", output.getvalue())
                self.assertIn("79.9%", output.getvalue())


@unittest.skipUnless(HELM and PROMTOOL, "local Helm and promtool required")
class ImageFilesystemAlertTests(unittest.TestCase):
    def test_alerts_fire_at_exact_thresholds_and_clear_on_recovery(self):
        result = render("--set", "imageFilesystem.claimName=fixture-imagefs")
        self.assertEqual(result.returncode, 0, result.stderr)
        items = list(kubernetes_yaml.objects(result.stdout))
        data = next(
            item["data"] for item in items if item["kind"] == "ConfigMap"
        )
        _, grafana = workload(items, "grafana")
        (mount,) = (
            mount
            for mount in grafana["volumeMounts"]
            if mount.get("subPath") == "image-filesystem-alerts.yaml"
        )
        rules = yaml.safe_load(data[mount["subPath"]])["groups"][0]["rules"]
        self.assertEqual(
            [rule["labels"]["severity"] for rule in rules],
            ["warning", "critical"],
        )

        node = 'node="fixture-node"'
        series = f"depositar_image_filesystem_used_percent{{{node}}}"
        values = []
        for available in (251, 250, 201, 200, 150, 400):
            with patch.object(
                image_filesystem.os, "statvfs", return_value=reading(available)
            ):
                sample = image_filesystem.metrics(Path(), "fixture-node")
            _, metric = sample.decode().splitlines()
            labels, value = metric.split()
            self.assertEqual(labels, series)
            values.append(value)
        checks = [
            *self.expect(rules[0], node, [0, 1, 1, 1, 1, 0]),
            *self.expect(rules[1], node, [0, 0, 0, 1, 1, 0]),
        ]
        path = Path(self.enterContext(TemporaryDirectory())) / "fixture.yaml"
        path.write_text(
            yaml.safe_dump(
                {
                    "tests": [
                        {
                            "interval": "1m",
                            "input_series": [
                                {
                                    "series": series,
                                    "values": " ".join([*values, "stale"]),
                                },
                                {
                                    "series": (
                                        f"{image_filesystem.INODES}{{{node}}}"
                                    ),
                                    "values": "80 0 75 74 80 0 stale",
                                },
                            ],
                            "promql_expr_test": checks,
                        }
                    ]
                }
            )
        )
        test = command(PROMTOOL, "test", "rules", str(path))
        self.assertEqual(test.returncode, 0, test.stdout + test.stderr)

    def expect(self, rule, node, values):
        (query,) = rule["data"]
        self.assertEqual(rule["condition"], query["refId"])
        self.assertEqual(query["datasourceUid"], "observability-metrics")
        self.assertTrue(query["model"]["instant"])
        self.assertEqual(rule["for"], "0s")
        self.assertEqual(rule["noDataState"], "NoData")
        expr = query["model"]["expr"]
        return [
            {
                "expr": expr,
                "eval_time": f"{minute}m",
                "exp_samples": [
                    {
                        "labels": f'{{{node},resource="blocks"}}',
                        "value": value,
                    },
                    {
                        "labels": f'{{{node},resource="inodes"}}',
                        "value": int(
                            (80, 0, 75, 74, 80, 0)[minute]
                            >= (
                                75
                                if rule["labels"]["severity"] == "warning"
                                else 80
                            )
                        ),
                    },
                ],
            }
            for minute, value in enumerate(values)
        ] + [{"expr": expr, "eval_time": "6m", "exp_samples": []}]
