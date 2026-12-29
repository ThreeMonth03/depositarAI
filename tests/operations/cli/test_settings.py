"""Check which site settings the launcher passes to operator commands."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import Mock, patch

from depositarai.operations import cli
from depositarai.operations.shared.paths import repository_root

ROOT = repository_root()
LAUNCHER = ROOT / "scripts/depositarai.py"


class CLIStartupTests(unittest.TestCase):
    def test_the_refresh_works_on_the_site_that_its_settings_name(self):
        """Its modules read these variables once, while they load."""
        variables = {
            "SITE_NAMESPACE": "library",
            "DEPOSITAR_SITE": json.dumps({"id": "library"}),
        }
        settings = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings /= "settings.json"
        seen = []

        def load(_module):
            seen.append({name: os.environ.get(name) for name in variables})
            return Mock()

        # Root can start the command, so a file can't choose its programs.
        more = {**variables, "PATH": "/tmp/x", "PYTHONPATH": "/tmp/x"}
        for text, expected in (
            (json.dumps({"environment": variables}), variables),
            (json.dumps({"environment": more}), variables),
            # Our own site needs no names, and the command itself complains
            # about settings that it can't read.
            ("{}", dict.fromkeys(variables)),
            ("[]", dict.fromkeys(variables)),
            ("no JSON", dict.fromkeys(variables)),
        ):
            settings.write_text(text)
            with (
                self.subTest(text=text),
                patch.dict(os.environ),
                patch.object(cli, "import_module", side_effect=load),
            ):
                for name in variables:
                    os.environ.pop(name, None)
                cli.main(["k3s-refresh", str(settings), "--preflight"])
                self.assertEqual(expected, seen[-1])

    def test_a_dataset_name_cannot_supply_the_site_settings(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        settings = root / "settings.json"
        settings.write_text("{}")
        # A file here can have the name of an action.
        name = root / "add"
        name.write_text(
            json.dumps(
                {
                    "environment": {
                        "SITE_NAMESPACE": "other",
                        "DEPOSITAR_SITE": "",
                    }
                }
            )
        )
        with (
            chdir(root),
            patch.dict(os.environ, SITE_NAMESPACE="library"),
            patch.object(cli, "import_module", return_value=Mock()),
        ):
            cli.main(
                [
                    "withdrawals",
                    str(settings),
                    "add",
                    "--dataset-name",
                    str(name),
                ]
            )
            self.assertEqual("library", os.environ["SITE_NAMESPACE"])

    def test_the_launcher_takes_only_the_site_from_the_settings(self):
        """The first program of the check says what the command gave it."""
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        programs = root / "programs"
        programs.mkdir()
        kubectl, seen = programs / "kubectl", root / "seen"
        kubectl.write_text(
            f'#!/bin/sh\nprintf \'%s\\n\' "$4" "$DEPOSITAR_SITE" "$PATH" '
            f'"$PYTHONPATH" > {seen}\nexit 1\n'
        )
        kubectl.chmod(0o755)
        for name in ("key", "ca"):
            (root / name).write_text("a" * 64)
            (root / name).chmod(0o600)
        built_in = ROOT / "src/depositarai/site.json"
        site = json.loads(built_in.read_text())
        site["address"] = "https://library.example.org"
        named = {"SITE_NAMESPACE": "library", "DEPOSITAR_SITE": ""}
        evil = {"PATH": str(root), "PYTHONPATH": str(root)}
        path = f"{programs}:{os.defpath}"

        def check(environment):
            settings = {
                "environment": environment,
                "root": str(root),
                "kubeconfig": "fixture",
                "api_key": str(root / "key"),
                "ca": str(root / "ca"),
                "embedding": {},
            }
            (root / "settings.json").write_text(json.dumps(settings))
            seen.unlink(missing_ok=True)
            command = [sys.executable, "-I", "-B", LAUNCHER, "k3s-refresh"]
            return subprocess.run(
                [*command, root / "settings.json", "--preflight"],
                env={"PATH": path, "PYTHONPATH": "kept"},
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )

        for address in ("", json.dumps(site)):
            with self.subTest(address=address):
                result = check(named | {"DEPOSITAR_SITE": address} | evil)
                self.assertIn('"stage": "certificates"', result.stdout)
                self.assertEqual(
                    ["library", address, path, "kept"],
                    seen.read_text().splitlines(),
                )
        for name, value in (
            ("SITE_NAMESPACE", "library --all"),
            ("SITE_NAMESPACE", ["library"]),
            ("SITE_NAMESPACE", None),
            ("DEPOSITAR_SITE", "library"),
            ("DEPOSITAR_SITE", "{}\n"),
        ):
            with self.subTest(name=name, value=value):
                result = check(named | {name: value})
                self.assertIn(f"have a wrong {name}", result.stderr)
                self.assertFalse(seen.exists())
