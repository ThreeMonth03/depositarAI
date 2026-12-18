"""The CI renderer installer must not trust downloads or alter host plugins."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.ci.tool_policy import MANIFEST, read_manifest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts/ci/install-compose.sh"
PINS = read_manifest((ROOT / MANIFEST).read_text())


class ComposeInstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(
            prefix="compose-installer-test-"
        )
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env_file = self.root / "github-env"
        self.env_file.touch()
        self.calls = self.root / "calls"
        self.payload = self.root / "payload"
        self.payload.write_text(
            '#!/bin/bash\nprintf "executed\\n" >> "$CALLS"\n'
            'printf "%s\\n" "${REPORTED_VERSION:-$EXPECTED_VERSION}"\n'
        )
        self.environment = {
            **os.environ,
            "PATH": str(self.bin) + ":" + os.environ["PATH"],
            "CALLS": str(self.calls),
            "TEST_DESTINATION": str(self.root),
            "PAYLOAD": str(self.payload),
            "EXPECTED_SHA256": PINS["compose_sha256"],
            "EXPECTED_VERSION": PINS["compose_version"],
        }
        self.stub(
            "uname",
            (
                'if [[ "$1" == -s ]]; then echo Linux; else echo '
                '"${TEST_ARCH:-x86_64}"; fi'
            ),
        )
        self.stub(
            "curl",
            (
                'printf "download\\n" >> "$CALLS"\n'
                'if [[ "${DOWNLOAD_FAIL:-0}" == 1 ]]; then exit 22; fi\n'
                "while (($#)); do\n"
                '  if [[ "$1" == --output ]]; then output="$2"; shift 2; '
                "else shift; fi\n"
                "done\n"
                'cp "$PAYLOAD" "$output"'
            ),
        )
        self.stub(
            "sha256sum",
            "read -r digest file\n"
            '[[ "$digest" == "$EXPECTED_SHA256" && -f "$file" ]] || exit 9\n'
            'printf "verified\\n" >> "$CALLS"\n'
            '[[ "${BAD_HASH:-0}" != 1 ]]',
        )
        self.stub(
            "docker",
            (
                '[[ "$*" == "compose version --short" ]] || exit 9\n'
                '[[ "$DOCKER_CONFIG" == "$TEST_DESTINATION"/'
                "depositar-compose.* ]] || exit 9\n"
                'printf "docker-selected\\n" >> "$CALLS"\n'
                'if [[ "${WRONG_DOCKER_VERSION:-0}" == 1 ]]; then echo '
                "2.38.2; exit 0; fi\n"
                '"$DOCKER_CONFIG/cli-plugins/docker-compose" version --short'
            ),
        )

    def stub(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/bash\nset -euo pipefail\n" + body + "\n")
        path.chmod(0o700)

    def run_installer(self, **environment):
        return subprocess.run(
            ["bash", str(SCRIPT), str(self.root)],
            env={**self.environment, **environment},
            cwd=ROOT,
            text=True,
            capture_output=True,
            timeout=10,
        )

    def test_verified_plugin_is_scoped_to_fresh_runner_config(self):
        result = self.run_installer(DOCKER_CONFIG="/do/not/change")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.calls.read_text().splitlines(),
            [
                "download",
                "verified",
                "executed",
                "docker-selected",
                "executed",
            ],
        )
        line = result.stdout.strip()
        self.assertTrue(line.startswith("DOCKER_CONFIG="), line)
        config = Path(line.split("=", 1)[1])
        self.assertEqual(config.parent, self.root)
        self.assertTrue(config.name.startswith("depositar-compose."))
        self.assertEqual(config.stat().st_mode & 0o777, 0o700)
        plugin = config / "cli-plugins/docker-compose"
        self.assertEqual(plugin.stat().st_mode & 0o777, 0o700)

    def test_checksum_failure_cannot_execute_or_select_plugin(self):
        result = self.run_installer(BAD_HASH="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA256", result.stderr)
        self.assertEqual(
            self.calls.read_text().splitlines(), ["download", "verified"]
        )
        self.assertEqual(result.stdout, "")
        self.assertFalse(list(self.root.glob("depositar-compose.*")))

    def test_network_failure_never_selects_plugin(self):
        result = self.run_installer(DOWNLOAD_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.calls.read_text().splitlines(), ["download"])
        self.assertEqual(result.stdout, "")

    def test_version_mismatch_never_selects_plugin(self):
        result = self.run_installer(REPORTED_VERSION="2.38.2")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected version", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_docker_selecting_another_plugin_never_exports_config(self):
        result = self.run_installer(WRONG_DOCKER_VERSION="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not select", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_github_adapter_exports_only_the_verified_config(self):
        paths = self.root / "github-path"
        paths.touch()
        result = subprocess.run(
            [
                "bash",
                "scripts/ci/github-env.sh",
                "install-compose",
                str(self.root),
            ],
            cwd=ROOT,
            env={
                **self.environment,
                "GITHUB_ENV": str(self.env_file),
                "GITHUB_PATH": str(paths),
            },
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(
            self.env_file.read_text(), r"^DOCKER_CONFIG=/[^\n]+\n$"
        )
        self.assertEqual(paths.read_text(), "")

    def test_other_architectures_fail_before_download(self):
        result = self.run_installer(TEST_ARCH="aarch64")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.calls.exists())
        self.assertEqual(result.stdout, "")

    def test_invalid_destination_fails_before_download(self):
        self.root = Path("/")
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.calls.exists())


if __name__ == "__main__":
    unittest.main()
