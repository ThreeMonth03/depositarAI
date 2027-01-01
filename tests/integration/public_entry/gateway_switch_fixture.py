"""Route disposable website containers through real Nginx and APISIX."""

import json
import os
import subprocess
import time
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from ipaddress import IPv4Network

from depositarai import private_io
from depositarai.operations.deployment import tls
from depositarai.operations.shared.container_logging import logging_config
from depositarai.website_backend.origin import OPERATOR_PREFIX
from scripts.ci.web.web_sessions import bind_mount
from tests.support.public_entry_antibot import generation_files
from tests.support.public_entry_gateway import PRIVATE_LISTENER_ALIAS

ROUTE_ROOT = "/etc/nginx/routes"


class GatewaySwitchFixture:
    def __init__(self, fixture, subnet, image, *, render_route, listener):
        self.fixture = fixture
        # Both website servers need their exact WEB_ORIGIN before nginx starts.
        self.listener = listener
        self.port = self.listener.getsockname()[1]
        self.project = fixture.project + "-gateway"
        self.ingress = self.project + "_ingress"
        self.network = fixture.project + "_release"
        self.subnet = IPv4Network(subnet)
        self.image = image
        self.revision = fixture.revisions[0]
        self.aliases = dict(zip(fixture.revisions, ("fixture-a", "fixture-b")))
        self.root = fixture.compose_file.parent / "gateway"
        self.routes = self.root / "routes"
        self.downloads = self.root / "download"
        self.root.mkdir(mode=0o700)
        self.routes.mkdir(mode=0o700)
        self.downloads.mkdir(mode=0o700)
        (self.downloads / "catalog.sqlite.gz").write_bytes(os.urandom(1 << 21))
        directory = fixture.profile.native_gateway_tls
        native = {
            "subnet": subnet,
            "apisix_serial": tls.certificate_serial(
                directory / "public-entry.pem"
            ),
        }
        self.route_text = {
            revision: render_route(alias, native_public=native).encode()
            for revision, alias in self.aliases.items()
        }

    def _plan(self):
        private = self.project + "_private"
        return {
            "name": self.project,
            "services": {"web-nginx": self._service()},
            "networks": {
                "route": {"external": True, "name": self.network},
                "ingress": {
                    "name": self.ingress,
                    "internal": True,
                    "attachable": False,
                    "ipam": {
                        "config": [
                            {
                                "subnet": str(self.subnet),
                                "gateway": str(self.subnet[1]),
                                "ip_range": str(
                                    tuple(self.subnet.subnets())[1]
                                ),
                            }
                        ]
                    },
                },
                "private": {
                    "name": private,
                    "internal": False,
                    "attachable": False,
                    "driver_opts": {
                        "com.docker.network.bridge.enable_icc": "false"
                    },
                },
            },
        }

    def _service(self):
        directory = self.fixture.profile.native_gateway_tls
        return {
            "init": True,
            "image": self.image,
            "runtime": "runc",
            "read_only": True,
            "user": f"{os.geteuid()}:{os.getegid()}",
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
            "cpus": 0.5,
            "mem_limit": 64 * 1024**2,
            "memswap_limit": 64 * 1024**2,
            "pids_limit": 32,
            "tmpfs": ["/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777"],
            "environment": {"NVIDIA_VISIBLE_DEVICES": "void"},
            "logging": logging_config(),
            "command": [
                "-c",
                f"{ROUTE_ROOT}/active.conf",
                "-g",
                "daemon off;",
            ],
            "volumes": [
                bind_mount(self.routes, ROUTE_ROOT),
                bind_mount(self.downloads, "/download"),
                *[
                    bind_mount(directory / name, f"{tls.MOUNT_ROOT}/{name}")
                    for name in generation_files("native-gateway")
                ],
            ],
            "networks": {
                "route": {},
                "ingress": {"ipv4_address": str(self.subnet[2])},
                "private": {"aliases": [PRIVATE_LISTENER_ALIAS]},
            },
            "ports": [
                {
                    "target": 8080,
                    "published": str(self.port),
                    "host_ip": "127.0.0.1",
                    "protocol": "tcp",
                }
            ],
            "healthcheck": {
                "test": [
                    "CMD-SHELL",
                    "wget -q -O /dev/null http://127.0.0.1:8080/healthz",
                ],
                "interval": "20s",
                "timeout": "5s",
                "retries": 5,
                "start_period": "30s",
                # Probe each second so a gateway start does not wait 20 s.
                "start_interval": "1s",
            },
        }

    def compose(self, *arguments, timeout=30):
        return self.fixture.command(
            [
                "docker",
                "compose",
                "--env-file",
                "/dev/null",
                "--project-name",
                self.project,
                "--file",
                str(self.root / "compose.json"),
                *arguments,
            ],
            timeout=timeout,
        )

    def _write_route(self, filename, revision, *, replace=True):
        fd = private_io.open_directory(self.routes)
        try:
            private_io.write_file(
                fd,
                filename,
                self.route_text[revision],
                replace=replace,
                max_bytes=16384,
            )
        finally:
            os.close(fd)

    def prepare_gateway(self):
        """Create the ingress networks before attaching the entry."""
        self._write_route("active.conf", self.revision, replace=False)
        fd = private_io.open_directory(self.root)
        try:
            private_io.write_json(
                fd, "compose.json", self._plan(), max_bytes=16384
            )
        finally:
            os.close(fd)
        self.compose("create", "--pull", "never")

    def start_gateway(self):
        self.listener.close()
        self.compose("up", "--wait", "--pull", "never", timeout=45)

    def cleanup_gateway(self):
        if (self.root / "compose.json").is_file():
            self.compose("down", "--timeout", "2", timeout=60)

    def _nginx(self, *arguments):
        self.compose("exec", "-T", "web-nginx", "nginx", *arguments)

    def _reload(self):
        self._nginx("-s", "reload", "-c", f"{ROUTE_ROOT}/active.conf")

    def _workers(self):
        # The fixture runs one nginx worker under the master in its own
        # container. A reload overlaps the two generations of workers.
        result = self.compose(
            "exec",
            "-T",
            "web-nginx",
            "sh",
            "-c",
            "master=$(cat /tmp/nginx.pid) && "
            'cat "/proc/$master/task/$master/children"',
        )
        return set(result.stdout.split())

    def switch(self, revision):
        """Reload the same gateway toward a ready fixture website server."""
        self._write_route("candidate.conf", revision)
        self._nginx("-t", "-c", f"{ROUTE_ROOT}/candidate.conf")
        self._write_route("active.conf", revision)
        try:
            previous = self._workers()
            self._reload()
            self._wait_for_release(revision, previous)
        except (
            AssertionError,
            OSError,
            subprocess.SubprocessError,
            ValueError,
        ):
            self._write_route("active.conf", self.revision)
            self._reload()
            raise
        self.revision = revision

    def _wait_for_release(self, revision, previous):
        deadline = time.monotonic() + 5
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                # A new private connection can reach the new worker while
                # APISIX still has a pooled TLS connection to the old one.
                if previous.isdisjoint(self._workers()) and (
                    self._served_revision(min(remaining, 1)) == revision
                ):
                    return
            except (OSError, HTTPException, ValueError):
                # A draining Nginx worker can close an accepted connection.
                pass
            time.sleep(0.1)
        raise AssertionError(
            "reloaded gateway did not reach the fixture website server"
        )

    def _served_revision(self, timeout):
        origin = f"http://127.0.0.1:{self.port}"
        path = OPERATOR_PREFIX + "/api/session"
        with closing(
            HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        ) as connection:
            connection.request(
                "POST",
                path,
                body=b"{}",
                headers={"Origin": origin, "Content-Type": "application/json"},
            )
            with connection.getresponse() as response:
                if response.status != 200:
                    return None
                session = json.loads(response.read(8192))
            connection.request(
                "DELETE",
                path,
                headers={
                    "Origin": origin,
                    "Authorization": "Bearer " + session["token"],
                },
            )
            with connection.getresponse() as response:
                if response.status != 200:
                    raise AssertionError("fixture session cleanup failed")
            return session["revision"]
