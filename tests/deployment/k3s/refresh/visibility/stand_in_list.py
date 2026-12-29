"""A catalog of three datasets, and the list of those that are withdrawn."""

import json
import runpy
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from depositarai import eligibility, private_io
from depositarai.operations import withdrawals
from depositarai.operations.deployment.refresh import (
    cluster as refresh_cluster,
)
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh import (
    status,
)
from depositarai.operations.deployment.refresh import visibility as watchdog
from depositarai.operations.metadata_sync import visibility
from depositarai.operations.shared.paths import repository_root

IDS = [f"00000000-0000-4000-8000-{n:012d}" for n in range(3)]
CATALOG = dict(zip(IDS, ("first", "second", "third"), strict=True))


def datasets(names):
    return {
        key: watchdog.Dataset(name, name, name) for key, name in names.items()
    }


class VisibilityFixture(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(TemporaryDirectory())
        self.enterContext(
            patch.object(
                status, "STATUS_FILE", Path(self.root) / "last-run.json"
            )
        )
        self.configmap = {
            "metadata": {
                "name": "eligibility-fixture",
                "uid": "fixture-uid",
                "resourceVersion": "12",
            },
            "data": {
                eligibility.FILE_NAME: eligibility.encode(0, {}).decode()
            },
        }
        self.cluster = SimpleNamespace(
            deadline=float("inf"),
            get=lambda *_: self.configmap,
            call=self.patch_configmap,
        )
        self.calls = []
        self.enterContext(patch.object(private_io, "locked_directory"))
        self.enterContext(
            patch.object(refresh_cluster, "Cluster", return_value=self.cluster)
        )
        self.active = {}
        self.enterContext(
            patch.object(
                watchdog,
                "routed_inputs",
                return_value=watchdog.RoutedInputs(
                    self.active, "eligibility-fixture"
                ),
            )
        )
        self.enterContext(
            patch.object(
                watchdog, "catalog_datasets", return_value=datasets(CATALOG)
            )
        )
        self.sleep = self.enterContext(patch.object(withdrawals.time, "sleep"))
        self.write_file = self.enterContext(
            patch.object(refresh_export, "_write")
        )

    def patch_configmap(self, *args, body):
        self.assertEqual(
            ("patch", "configmap", "eligibility-fixture"), args[:3]
        )
        self.calls.append(body)
        for action in body:
            section, key = action["path"].strip("/").split("/")
            if action["op"] == "test":
                if self.configmap[section][key] != action["value"]:
                    raise subprocess.CalledProcessError(1, "kubectl")
            else:
                self.configmap[section][key] = action["value"]

    def check(self, names, answers):
        with (
            patch.object(visibility, "public_names", return_value=set(names)),
            patch.object(visibility, "dataset_state", side_effect=answers),
        ):
            return watchdog.run({"root": self.root}, watchdog.CHECK)

    def run_cli(self, *arguments, command="withdrawals", **settings):
        root = repository_root()
        launcher = root / "scripts/depositarai.py"
        stdout, stderr = StringIO(), StringIO()
        with TemporaryDirectory() as temporary:
            config = Path(temporary) / "config.json"
            config.write_text(json.dumps({"root": temporary, **settings}))
            argv = [str(launcher), command, str(config), *arguments]
            with (
                patch.object(sys, "argv", argv),
                patch.object(sys, "path", list(sys.path)),
                redirect_stdout(stdout),
                redirect_stderr(stderr),
                self.assertRaises(SystemExit) as result,
            ):
                runpy.run_path(str(launcher), run_name="__main__")
        return result.exception.code, stdout.getvalue(), stderr.getvalue()

    def existing_download(self):
        archive = refresh_export.offered(self.root)
        archive.parent.mkdir(parents=True, mode=0o700)
        archive.touch()
        return archive

    def listed(self):
        raw = self.configmap["data"][eligibility.FILE_NAME].encode("ascii")
        return {
            key: entry["evidence"]
            for key, entry in eligibility.parse(raw).datasets.items()
        }
