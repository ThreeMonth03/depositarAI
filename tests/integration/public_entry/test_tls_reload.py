"""Run graceful TLS reload and automatic rollback with the pinned Nginx."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
import ssl
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from search.operations.deployment import tls, tls_reload, vm_tls
from search.operations.deployment.source_bundle import NGINX_BASE


CONFIG = b"""
worker_processes 1;
pid /tmp/nginx.pid;
error_log /dev/stderr crit;
events { worker_connections 32; }
http {
    client_body_temp_path /tmp/client;
    proxy_temp_path /tmp/proxy;
    fastcgi_temp_path /tmp/fastcgi;
    uwsgi_temp_path /tmp/uwsgi;
    scgi_temp_path /tmp/scgi;
    server {
        listen 8443 ssl;
        ssl_certificate /run/edge-tls/current/server.crt;
        ssl_certificate_key /run/edge-tls/current/server.key;
        location /healthz { return 200 '{"status":"ok"}'; }
    }
}
"""


@unittest.skipUnless(
    os.environ.get("DEPOSITAR_TEST_PUBLIC_ENTRY_RUNTIME") == "1",
    "pinned Nginx requires isolated runtime opt-in",
)
class TLSReloadRuntimeTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.ca = self.root / "ca"
        self.live = self.root / "live"
        self.live.mkdir(mode=0o700)
        tls.create_ca(self.ca)
        self.first = self.stage("first")
        self.second = self.stage("second")
        self.third = self.stage("third")
        tls_reload.select(self.live, self.first)
        tls_reload.write(self.live, "nginx.conf", CONFIG)
        self.container = "tls-reload-fixture-" + uuid4().hex
        self.start()

    def stage(self, name):
        source = self.root / name
        tls.issue_generation(
            self.ca,
            source,
            {"office.example.test": "server", "vm-client": "client"},
        )
        return tls_reload.stage(
            self.live,
            {
                "server.crt": source / "office.example.test.pem",
                "server.key": source / "office.example.test.key",
                "client.crt": source / "vm-client.pem",
                "client.key": source / "vm-client.key",
                "origin-ca.crt": source / tls.CA_CERT,
            },
        )

    def docker(self, args, *, check=True):
        return subprocess.run(
            ["docker", *args],
            check=check,
            capture_output=True,
            timeout=30,
            text=True,
        ).stdout.strip()

    def start(self):
        self.addCleanup(self.docker, ["rm", "-f", self.container], check=False)
        self.docker(
            [
                "run",
                "--detach",
                "--pull",
                "never",
                "--name",
                self.container,
                "--label",
                "com.docker.compose.project=" + self.container,
                "--label",
                "com.docker.compose.service=edge",
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "--read-only",
                "--cap-drop",
                "ALL",
                "--tmpfs",
                "/tmp",
                "-e",
                "NVIDIA_VISIBLE_DEVICES=void",
                "-p",
                "127.0.0.1::8443",
                "--mount",
                f"type=bind,src={self.live},dst=/run/edge-tls,readonly",
                "--entrypoint",
                tls_reload.NGINX,
                NGINX_BASE,
                "-c",
                "/run/edge-tls/nginx.conf",
                "-g",
                "daemon off;",
            ]
        )
        address = self.docker(["port", self.container, "8443"])
        self.port = int(address.rsplit(":", 1)[1])
        self.context = ssl.create_default_context(
            cafile=str(self.ca / tls.CA_CERT)
        )
        until = time.monotonic() + 5
        while True:
            try:
                self.request()
                return
            except OSError:
                if time.monotonic() >= until:
                    raise
                time.sleep(0.05)

    def request(self):
        with closing(
            vm_tls._VMConnection(
                "office.example.test", "127.0.0.1", self.port, self.context
            )
        ) as conn:
            conn.connect()
            cert = conn.sock.getpeercert(binary_form=True)
            conn.request("GET", "/healthz")
            response = conn.getresponse()
            self.assertEqual(
                (response.status, response.read()), (200, b'{"status":"ok"}')
            )
            return cert

    def reload(self):
        tls_reload.nginx_reload(
            self.docker, self.container, config="/run/edge-tls/nginx.conf"
        )

    def assert_serves(self, generation):
        pem = tls.certificate_bundle(generation / "server.crt")[0]
        self.assertEqual(
            self.request(), ssl.PEM_cert_to_DER_cert(pem.decode("ascii"))
        )

    def test_serves_continuously_and_restores_old_leaf_after_failed_probe(
        self,
    ):
        stop, served = Event(), Event()
        before = self.docker(
            ["inspect", "--format", "{{.Id}}", self.container]
        )

        def watch():
            count = 0
            while not stop.is_set():
                self.request()
                count += 1
                served.set()
            return count

        with ThreadPoolExecutor(max_workers=1) as pool:
            monitor = pool.submit(watch)
            try:
                self.assertTrue(served.wait(3))
                self.switch_and_rollback()
            finally:
                stop.set()
            self.assertGreater(monitor.result(timeout=3), 1)
        after = self.docker(["inspect", "--format", "{{.Id}}", self.container])
        self.assertEqual(before, after)

    def switch_and_rollback(self):
        self.assert_serves(self.first)
        tls_reload.activate_generation(
            self.live, self.first, self.second, self.reload
        )
        self.assert_serves(self.second)

        def probe():
            if tls_reload.current(self.live) == self.third:
                self.assert_serves(self.third)
                raise OSError
            self.assert_serves(self.second)

        with self.assertRaisesRegex(tls.RotationError, "^tls_reload_failed$"):
            tls_reload.activate_generation(
                self.live, self.second, self.third, self.reload, probe=probe
            )
        self.assert_serves(self.second)

    def test_vm_rotation_verifies_leaf_and_https_health(self):
        ca = self.ca / tls.CA_CERT
        options = SimpleNamespace(
            public_origin=f"https://office.example.test:{self.port}",
            vm_dir=self.live,
            probe_address="127.0.0.1",
            materials=self.second,
            office_ca=ca,
            client_ca=ca,
        )
        self.assert_serves(self.first)
        with patch.object(vm_tls, "PROJECT", self.container):
            vm_tls.rotate(options, lambda args: self.docker(args).encode())
        self.assert_serves(self.second)
