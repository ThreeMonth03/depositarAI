"""Timers delete old logs, and the files of shared searches."""

import os
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from textwrap import dedent

from depositarai.operations.shared.paths import repository_root
from tests.deployment.k3s.chart.render import (
    DEPLOY,
)


class LogExpiryTests(unittest.TestCase):
    def test_idle_expiry_is_scheduled_independently_of_writers(self):
        units = DEPLOY / "systemd"
        for name, schedule in (
            ("k3s", "daily"),
            ("trace", "hourly"),
        ):
            with self.subTest(timer=name):
                timer = (
                    units / f"depositarai-{name}-expiry.timer"
                ).read_text()
                self.assertIn(f"OnCalendar={schedule}\n", timer)
                self.assertIn("Persistent=true\n", timer)
                self._enable_timer(name)
        self.assertNotIn(
            "\nUser=",
            (units / "depositarai-trace-expiry.service.example").read_text(),
        )
        self.assertIn(
            "scripts/depositarai.py shared-searches prune --root ",
            (units / "depositarai-trace-expiry.service.example").read_text(),
        )

    def _enable_timer(self, name):
        unit = f"depositarai-{name}-expiry.timer"
        with tempfile.TemporaryDirectory() as tmp:
            scope = ["--global"] if name == "trace" else []
            units = Path(tmp) / "etc/systemd" / ("user" if scope else "system")
            units.mkdir(parents=True)
            (units / "timers.target").touch()
            shutil.copyfile(DEPLOY / "systemd" / unit, units / unit)
            result = subprocess.run(
                ["systemctl", *scope, "--root", tmp, "enable", unit],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(
                (units / "timers.target.wants" / unit).is_symlink()
            )

    def test_archive_command_expires_only_aged_archives_in_site_namespace(
        self,
    ):
        service = (
            DEPLOY / "systemd/depositarai-k3s-expiry.service"
        ).read_text()
        self.check_archives(service, extended=False)

    def test_the_guide_extends_expiry_only_to_the_named_pods(self):
        page = repository_root() / "docs/guide/operations/open-to-visitors.md"
        (metrics,) = [
            dedent(block.removeprefix("sh\n"))
            for block in page.read_text().split("```")[1::2]
            if "metrics_*" in block
        ]
        traefik = metrics.replace("metrics_*", "kube-system_traefik-*")
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(DEPLOY / "systemd/depositarai-k3s-expiry.service", tmp)
            script = 'sudo() { "$@"; }\nsystemctl() { :; }\n'
            script += metrics + traefik
            subprocess.run(
                ["bash", "-ec", script.replace("/etc/systemd/system", tmp)],
                check=True,
            )
            service = Path(tmp, "depositarai-k3s-expiry.service").read_text()
        self.check_archives(service, extended=True)

    def check_archives(self, service, *, extended):
        # Apply the namespace substitution from open-to-visitors.md.
        service = service.replace("/pods/depositarai_", "/pods/library_")
        (command,) = [
            line.removeprefix("ExecStart=")
            for line in service.splitlines()
            if line.startswith("ExecStart=")
        ]
        with tempfile.TemporaryDirectory() as tmp:
            paths = {}
            for pod, remove in (
                ("library_api", True),
                ("depositarai_api", False),
                ("depositarai-shadow_api", False),
                ("metrics_prometheus", extended),
                ("depositarai-metrics_prometheus", False),
                ("depositarai-observability_alloy", False),
                ("kube-system_traefik-test", extended),
                ("kube-system_other", False),
                ("default_foreign", False),
            ):
                container = Path(tmp) / pod / "app"
                container.mkdir(parents=True)
                for name, old in (
                    ("0.log.20261212.gz", True),
                    ("0.log", True),
                    ("0.log.20261215", False),
                ):
                    path = container / name
                    path.touch()
                    if old:
                        age = time.time() - 25 * 3600
                        os.utime(path, (age, age))
                    paths[path] = not (remove and name.endswith(".gz"))
            result = subprocess.run(
                [
                    arg.replace("/var/log/pods", tmp)
                    for arg in shlex.split(command)
                ],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual({path: path.exists() for path in paths}, paths)
