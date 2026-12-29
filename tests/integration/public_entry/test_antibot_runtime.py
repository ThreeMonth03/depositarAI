"""Opt-in real Anubis/Nginx acceptance with a disposable CPU-only fake gateway.

Only this fixture's Compose project is created/stopped. It publishes no host
ports, never imports inference code, and uses immutable preselected images.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from depositarai.operations.deployment import tls
from depositarai.operations.image_recipes import ANUBIS_IMAGE, NGINX_BASE
from tests.integration.network_fixture import retry_networks
from tests.integration.public_entry import runtime_fixture
from tests.support import public_entry_modes as modes
from tests.support.public_entry.fixture import BROWSER_HEADERS
from tests.support.public_entry_antibot import (
    INGRESS,
    NETWORK,
    pinned_edge,
    render_antibot,
)
from tests.support.public_entry_images import PROBE_IMAGE

pytestmark = pytest.mark.docker(job="entry-policy")

FIXTURES = Path(__file__).with_name("fixtures")


class AntibotRuntimeTests(unittest.TestCase):
    def command(self, *argv, timeout=45):
        result = subprocess.run(
            argv, text=True, capture_output=True, timeout=timeout, check=False
        )
        if result.returncode:
            self.fail(
                "isolated antibot command failed: " + result.stderr[-2000:]
            )
        return result.stdout

    def compose(self, *args, timeout=45):
        return self.command(
            "docker",
            "compose",
            "--project-name",
            self.project,
            "--file",
            str(self.compose_file),
            *args,
            timeout=timeout,
        )

    def prepare_browser_tls(self, directory, edge):
        directory.mkdir(mode=0o700)
        self.command(
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=public.test",
            "-addext",
            "subjectAltName=DNS:public.test",
            "-keyout",
            str(directory / "key.pem"),
            "-out",
            str(directory / "cert.pem"),
        )
        edge["volumes"].append(
            {
                "type": "bind",
                "source": str(directory),
                "target": "/fixture-tls",
                "read_only": True,
            }
        )

    def check_browser_assets(self):
        image = os.environ["DEPOSITAR_TEST_ANUBIS_BROWSER_IMAGE"]
        web = runtime_fixture.ROOT / "web"
        script = Path(__file__).with_name("anubis_assets.cjs").read_text()
        container = self.project + "-browser"
        try:
            self.command(
                "docker",
                "run",
                "--rm",
                "--name",
                container,
                "--pull",
                "never",
                "--network",
                f"{self.project}_{NETWORK}",
                "--user",
                f"{os.geteuid()}:{os.getegid()}",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "-e",
                "NVIDIA_VISIBLE_DEVICES=void",
                "-e",
                "HOME=/tmp/browser-home",
                "--shm-size",
                "256m",
                "--mount",
                f"type=bind,src={web},dst=/web,readonly",
                "--workdir",
                "/web",
                image,
                "node",
                "-e",
                script,
                timeout=180,
            )
        except subprocess.TimeoutExpired:
            subprocess.run(
                ["docker", "rm", "-f", container],
                capture_output=True,
                timeout=15,
                check=False,
            )
            raise AssertionError(
                "isolated Chromium fixture timed out"
            ) from None

    @retry_networks
    def test_real_challenge_gate_keeps_json_and_post_boundaries_across_restart(
        self,
    ):
        uid, gid = os.geteuid(), os.getegid()
        if uid == 0:
            self.skipTest("disposable runtime requires a non-root operator")
        with tempfile.TemporaryDirectory(
            prefix="depositar-antibot-runtime-"
        ) as tmp:
            root = Path(tmp)
            root.chmod(0o700)
            private = root / "public-entry"
            private.mkdir(mode=0o700)
            signing_key = root / "signing-key"
            signing_key.write_text("a" * 64 + "\n")
            signing_key.chmod(0o600)
            network = runtime_fixture.PublicEntryRuntimeFixture.networks()[
                "website"
            ]
            tls.create_ca(root / "ca")
            tls.issue_generation(root / "ca", root / "tls", tls.NATIVE_PEERS)
            modes.initialize(root)
            config = SimpleNamespace(
                native_gateway_tls=root / "tls",
                network_subnets={
                    NETWORK: network["ipam"]["config"][0]["subnet"]
                },
                antibot_signing_key_file=signing_key,
                state_root=root,
                public_origin="https://public.test:9443",
                trusted_proxy_cidrs=(),
                loopback_port=18084,
            )
            plan = render_antibot(config)
            for name, content in plan["assets"].items():
                path = private / name
                if name == "antibot-nginx.conf":
                    content = content.replace(
                        "http://127.0.0.1:8923", "http://127.0.0.1:8924"
                    ).replace(
                        "listen 8080;",
                        "listen 8080; listen 9443 ssl; "
                        "ssl_certificate /fixture-tls/cert.pem; "
                        "ssl_certificate_key /fixture-tls/key.pem;",
                    )
                path.write_text(content)
                path.chmod(0o600)
            (private / "antibot-data").mkdir(mode=0o700)
            for name, source in (
                ("gateway.py", FIXTURES / "antibot_gateway.py"),
                ("probe.py", FIXTURES / "antibot_probe.py"),
                (
                    "observer.py",
                    Path(__file__).with_name("anubis_observer.py"),
                ),
            ):
                path = root / name
                shutil.copyfile(source, path)
                path.chmod(0o600)
            images = {
                "anubis": ANUBIS_IMAGE,
                "nginx": NGINX_BASE,
                "python": PROBE_IMAGE,
            }
            for name, image in images.items():
                images[name] = self.command(
                    "docker", "image", "inspect", image, "--format", "{{.Id}}"
                ).strip()
                self.assertRegex(images[name], r"^sha256:[0-9a-f]{64}$")
            services = plan["services"]
            services["public-edge"].pop("ports")
            services["public-edge"]["networks"].pop(INGRESS)
            services["public-edge"]["networks"][NETWORK]["aliases"] = [
                "public.test"
            ]
            services["public-edge"]["image"] = images["nginx"]
            self.prepare_browser_tls(
                root / "browser-tls", services["public-edge"]
            )
            services["antibot"]["image"] = images["anubis"]
            common = {
                "image": images["python"],
                "user": f"{uid}:{gid}",
                "runtime": "runc",
                "read_only": True,
                "cpus": 0.25,
                "mem_limit": "64m",
                "pids_limit": 32,
                "cap_drop": ["ALL"],
                "security_opt": ["no-new-privileges:true"],
                "networks": [NETWORK],
                "environment": {
                    "NVIDIA_VISIBLE_DEVICES": "void",
                    "PYTHONDONTWRITEBYTECODE": "1",
                },
                "volumes": [
                    {
                        "type": "bind",
                        "source": str(root),
                        "target": "/fixture",
                        "read_only": True,
                    }
                ],
            }
            services["public-entry"] = {
                **common,
                "entrypoint": ["python", "/fixture/gateway.py"],
                "depends_on": {
                    "public-edge": {"condition": "service_healthy"}
                },
            }
            services["anubis-observer"] = {
                **common,
                "entrypoint": ["python", "/fixture/observer.py"],
                "network_mode": "service:public-edge",
            }
            services["anubis-observer"].pop("networks")
            services["probe"] = {
                **common,
                "entrypoint": ["python", "-c", "import time; time.sleep(600)"],
            }
            services["second-probe"] = dict(services["probe"])
            network["ipam"]["config"][0]["ip_range"] = pinned_edge(
                config.network_subnets[NETWORK]
            )[0]
            self.project = "depositar-antibot-test-" + uuid.uuid4().hex[:12]
            self.compose_file = root / "compose.json"
            self.compose_file.write_text(
                json.dumps(
                    {
                        "services": services,
                        "networks": {NETWORK: network},
                    }
                )
            )
            self.compose_file.chmod(0o600)
            try:
                self.compose("up", "--detach", "--wait", timeout=90)
                self.check_browser_assets()
                outcome = json.loads(
                    self.compose(
                        "exec",
                        "-T",
                        "probe",
                        "python",
                        "/fixture/probe.py",
                        json.dumps(BROWSER_HEADERS),
                        timeout=150,
                    )
                )
                self.assertEqual(outcome.pop("status"), "passed")
                cookie = outcome.pop("cookie")
                cookie_header = "; ".join(
                    k + "=" + v for k, v in cookie.items()
                )
                request_script = (
                    "import http.client,json; c=http.client."
                    "HTTPConnection('public-edge',8080,timeout=10); "
                    "c.request('POST','/api/turn',body='{}',headers="
                    + repr(
                        {
                            "Host": "public.test:9443",
                            "Cookie": cookie_header,
                            **BROWSER_HEADERS,
                        }
                    )
                    + "); r=c.getresponse(); print(json."
                    "dumps({'status':r.status,'body':r.read()."
                    "decode()}))"
                )
                # Another socket address cannot reuse the first browser's
                # proof.
                second = json.loads(
                    self.compose(
                        "exec",
                        "-T",
                        "second-probe",
                        "python",
                        "-c",
                        request_script,
                    )
                )
                self.assertEqual(second["status"], 403)
                self.assertEqual(
                    json.loads(second["body"])["error"]["code"],
                    "challenge_required",
                )
                time.sleep(1)
                self.compose("stop", "antibot")
                unavailable = json.loads(
                    self.compose(
                        "exec", "-T", "probe", "python", "-c", request_script
                    )
                )
                self.assertEqual(unavailable["status"], 503)
                self.compose("up", "--detach", "--wait", "antibot", timeout=60)
                recovered = json.loads(
                    self.compose(
                        "exec", "-T", "probe", "python", "-c", request_script
                    )
                )
                self.assertEqual(recovered["status"], 200)
                self.assertFalse(
                    (private / "antibot-data" / "anubis.bdb").exists()
                )
            except AssertionError as error:
                logs = self.compose(
                    "logs",
                    "--no-color",
                    "--tail",
                    "30",
                    "public-edge",
                    "antibot",
                )
                self.fail(str(error) + "\n" + logs[-4000:])
            finally:
                self.compose("down", "--volumes", timeout=60)


if __name__ == "__main__":
    unittest.main()
