"""Smoke-test the exact local Nginx bootstrap asset when opted in."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path

import pytest

from search.operations.deployment import edge_assets

pytestmark = [pytest.mark.integration, pytest.mark.host_runtime]

FIXTURES = Path(__file__).with_name("fixtures")


@unittest.skipUnless(
    os.environ.get("DEPOSITAR_TEST_GATEWAY_IMAGE"),
    "native bootstrap smoke requires an explicit existing immutable "
    "Nginx image",
)
@pytest.mark.web_bootstrap
class NativeBootstrapTests(unittest.TestCase):
    def run_bootstrap(self, config):
        """No pulls, models, bridge networks, published ports, or live
        services.
        """
        image = os.environ["DEPOSITAR_TEST_GATEWAY_IMAGE"]
        self.assertRegex(image, r"\Asha256:[0-9a-f]{64}\Z")
        uid, gid = (
            (os.geteuid(), os.getegid()) if os.geteuid() else (65532, 65532)
        )
        with tempfile.TemporaryDirectory(
            prefix="depositar-bootstrap-test-"
        ) as name:
            root = Path(name)
            fixture = root / "fixture"
            fixture.mkdir(mode=0o755)
            fixture.chmod(0o755)
            config_path, cidfile = (
                fixture / "bootstrap.conf",
                root / "container.cid",
            )
            config_path.write_bytes(config)
            config_path.chmod(0o644)
            client = root / "docker-client"
            client.mkdir(mode=0o700)
            prefix = [
                "docker",
                "--host",
                "unix:///var/run/docker.sock",
                "--config",
                str(client),
            ]
            script = FIXTURES / "nginx_bootstrap.sh"
            shutil.copyfile(script, fixture / script.name)
            (fixture / script.name).chmod(0o644)
            argv = [
                *prefix,
                "run",
                "--rm",
                "--pull",
                "never",
                "--cidfile",
                str(cidfile),
                "--name",
                "depositar-bootstrap-test-" + uuid.uuid4().hex,
                "--runtime",
                "runc",
                "--network",
                "none",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--user",
                f"{uid}:{gid}",
                "--cpus",
                "0.5",
                "--memory",
                "64m",
                "--pids-limit",
                "32",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
                "-e",
                "NVIDIA_VISIBLE_DEVICES=void",
                "-e",
                "CUDA_VISIBLE_DEVICES=",
                "--mount",
                f"type=bind,src={fixture},dst=/fixture,readonly",
                "--entrypoint",
                "/bin/sh",
                image,
                "-e",
                "/fixture/nginx_bootstrap.sh",
            ]
            environment = {"PATH": os.defpath, "LC_ALL": "C"}
            try:
                return subprocess.run(
                    argv,
                    timeout=30,
                    env=environment,
                    capture_output=True,
                    text=True,
                    check=False,
                )
            finally:
                # A timed-out Docker client does not prove its container
                # exited.
                # Remove only this test's exact cid; never force any live peer.
                if cidfile.is_file():
                    cid = cidfile.read_text().strip()
                    if re.fullmatch(r"[0-9a-f]{64}", cid):
                        subprocess.run(
                            [*prefix, "container", "rm", "--force", cid],
                            timeout=10,
                            env=environment,
                            capture_output=True,
                            check=False,
                        )

    def test_exact_bootstrap_serves_health_only_on_readonly_nonroot_rootfs(
        self,
    ):
        result = self.run_bootstrap(edge_assets.BOOTSTRAP)
        self.assertEqual(
            result.returncode, 0, "readonly Nginx bootstrap failed"
        )
        self.assertEqual(
            json.loads(result.stdout),
            {"nginx_t": True, "healthz": 200, "other": 503},
        )
