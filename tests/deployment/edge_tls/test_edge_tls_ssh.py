"""Exercise the private SSH forward without a system daemon or Docker."""

import getpass
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack, contextmanager
from errno import EADDRINUSE
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from random import randrange
from shlex import join
from threading import Thread

import pytest

from depositarai.operations.deployment import edge_tls_ssh, edge_tls_ssh_stdio
from depositarai.operations.deployment.proxy_tls_config import ASSETS, LOOPBACK

SSHD = "/usr/sbin/sshd"


class OriginHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"fixture origin")

    def log_message(self, *_):
        pass


@contextmanager
def process(command):
    with subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=True,
    ) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
            child.wait(timeout=5)


@contextmanager
def reserve_port():
    # Keep the numeric OpenSSH ports outside Linux's default ephemeral range.
    with socket.socket() as probe:
        while True:
            port = randrange(20_000, 32_768)
            try:
                probe.bind((LOOPBACK, port))
                break
            except OSError as error:
                if error.errno != EADDRINUSE:
                    raise
        yield probe


def make_key(path):
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", path],
        check=True,
        timeout=5,
    )
    return path.with_suffix(".pub").read_text().strip()


def probe(port, *, timeout=1):
    connection = HTTPConnection(LOOPBACK, port, timeout=timeout)
    try:
        connection.request("GET", "/healthz")
        with connection.getresponse() as response:
            return response.status, response.read()
    finally:
        connection.close()


class ReverseSettingsTests(unittest.TestCase):
    def test_k3s_forward_is_loopback_and_requires_one_origin(self):
        settings = {
            "ssh_target": "fixture@depositarai.test",
            "ssh_port": 22,
            "forward_port": 18443,
            "k3s_origin_port": 29443,
        }
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / "reverse.json"
        path.touch(mode=0o600)
        path.write_text(json.dumps(settings))
        command = edge_tls_ssh.reverse_command(path)
        self.assertEqual(command.count("-R"), 1)
        self.assertEqual(
            command[command.index("-R") + 1],
            "127.0.0.1:18443:127.0.0.1:29443",
        )
        for overrides in (
            {"k3s_origin_port": True},
            {"k3s_origin_port": "29443"},
            {"k3s_origin_port": 65536},
            {"state_root": str(root)},
            {"origin_address": "192.0.2.7"},
        ):
            with self.subTest(overrides=overrides):
                path.write_text(json.dumps(settings | overrides))
                with self.assertRaises(ValueError):
                    edge_tls_ssh.reverse_command(path)


# OpenSSH takes numeric ports after the fixture releases its reservations.
@pytest.mark.xdist_group("reverse-ssh")
@unittest.skipUnless(
    os.geteuid() != 0 and Path(SSHD).is_file(), "requires unprivileged sshd"
)
class ReverseSSHTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(directory)
        self.vm = self.root / ".config/depositar-edge-tls"
        self.vm.mkdir(parents=True, mode=0o700)
        self.username = getpass.getuser()
        self.origin = ThreadingHTTPServer((LOOPBACK, 0), OriginHandler)
        self.addCleanup(self.origin.server_close)
        worker = Thread(target=self.origin.serve_forever)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(self.origin.shutdown)
        self.proxy_key = make_key(self.root / "transport_id")
        self.forward_key = make_key(self.root / "id")
        self.inner_host = make_key(self.vm / "host")
        self.outer_host = make_key(self.root / "outer_host")
        self.start_ssh()

    def start_ssh(self):
        for attempt in range(4):
            self.stack = self.enterContext(ExitStack())
            try:
                self.command = self.configure_ssh(self.stack)
            except AssertionError as error:
                self.stack.close()
                if attempt == 3 or "Address already in use" not in str(error):
                    raise
            else:
                return

    def configure_ssh(self, stack):
        self.forward = stack.enter_context(reserve_port())
        outer_listener = stack.enter_context(reserve_port())
        self.port = self.forward.getsockname()[1]
        self.outer_port = outer_listener.getsockname()[1]
        outer = self.root / "outer.conf"
        outer.write_text(
            f"ListenAddress {LOOPBACK}:{self.outer_port}\n"
            f"HostKey {self.root / 'outer_host'}\n"
            f"PidFile {self.root / 'sshd.pid'}\n"
            f"AuthorizedKeysFile {self.root / 'outer_keys'}\n"
            "StrictModes no\nUsePAM no\nAuthenticationMethods publickey\n"
        )
        stdio = join(
            [
                "env",
                f"HOME={self.root}",
                sys.executable,
                "-B",
                edge_tls_ssh_stdio.__file__,
            ]
        )
        (self.root / "outer_keys").write_text(
            f'restrict,command="{stdio}" {self.proxy_key}\n'
        )
        keys = self.vm / "tunnel_authorized_keys"
        keys.write_text(
            f'restrict,port-forwarding,permitlisten="{LOOPBACK}:{self.port}" '
            f"{self.forward_key}\n"
        )
        options = (ASSETS / "ssh-reverse-sshd.conf").read_text()
        (self.vm / "sshd.conf").write_text(
            f"HostKey {self.vm / 'host'}\nAllowUsers {self.username}\n"
            # Fixture keys are under a world-writable temporary directory.
            f"StrictModes no\nAuthorizedKeysFile {keys}\n{options}"
        )
        (self.root / "known_hosts").write_text(
            f"[{LOOPBACK}]:{self.outer_port} {self.outer_host}\n"
            f"{edge_tls_ssh.INNER_HOST} {self.inner_host}\n"
        )
        (self.root / "sshd.pid").unlink(missing_ok=True)
        outer_listener.close()
        daemon = stack.enter_context(process([SSHD, "-D", "-e", "-f", outer]))
        self.wait_for(lambda: (self.root / "sshd.pid").exists(), 5, daemon)
        settings = self.root / "reverse.json"
        settings.touch(mode=0o600)
        settings.write_text(
            json.dumps(
                {
                    "ssh_target": f"{self.username}@{LOOPBACK}",
                    "ssh_port": self.outer_port,
                    "forward_port": self.port,
                    "k3s_origin_port": self.origin.server_port,
                }
            )
        )
        return edge_tls_ssh.reverse_command(settings)

    def wait_for(self, ready, seconds, child):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if child.poll() is not None:
                self.fail(child.stderr.read().decode(errors="replace"))
            try:
                if ready():
                    return
            except OSError:
                pass
            time.sleep(0.1)
        self.fail("fixture did not become ready")

    def test_only_the_enrolled_remote_tcp_listener_is_available(self):
        with reserve_port() as listener:
            other = listener.getsockname()[1]
        plain = self.command[: self.command.index("-R")]
        target = self.command[-2:]
        for arguments, diagnostic in (
            (
                ["-R", f"{LOOPBACK}:{other}:{LOOPBACK}:1"],
                b"remote port forwarding failed",
            ),
            (
                ["-R", f"{self.root / 'forward.sock'}:{LOOPBACK}:1"],
                b"remote port forwarding failed",
            ),
            (
                ["-W", f"{LOOPBACK}:{self.origin.server_port}"],
                b"administratively prohibited",
            ),
        ):
            with self.subTest(arguments=arguments):
                result = subprocess.run(
                    [*plain, *arguments, *target],
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
                self.assertEqual(result.returncode, 255, result.stderr)
                self.assertIn(diagnostic, result.stderr)
        plain.remove("-N")
        result = subprocess.run(
            [*plain, *target, "true"],
            capture_output=True,
            timeout=5,
            check=False,
        )
        self.assertEqual(result.returncode, 255, result.stderr)
        self.assertIn(b"open failed", result.stderr)

    @contextmanager
    def start_forward(self, healthy):
        for attempt in range(4):
            self.forward.close()
            with process(self.command) as child:
                try:
                    self.wait_for(
                        lambda: probe(self.port) == healthy, 5, child
                    )
                except AssertionError as error:
                    if (
                        attempt == 3
                        or "remote port forwarding failed" not in str(error)
                    ):
                        raise
                    # A refusal alone also covers policy errors. Confirm the
                    # collision before choosing a new permitted listener.
                    with socket.socket() as probe_socket:
                        try:
                            probe_socket.bind((LOOPBACK, self.port))
                        except OSError as conflict:
                            if conflict.errno != EADDRINUSE:
                                raise
                        else:
                            raise
                else:
                    yield child
                    return
            self.stack.close()
            self.start_ssh()

    def test_forward_recovers_after_an_unresponsive_client_holds_the_port(
        self,
    ):
        healthy = (200, b"fixture origin")
        with self.start_forward(healthy) as old:
            old.send_signal(signal.SIGSTOP)
            with self.assertRaises(TimeoutError):
                probe(self.port)
            conflict = subprocess.run(
                self.command, capture_output=True, timeout=5, check=False
            )
            self.assertEqual(conflict.returncode, 255, conflict.stderr)
            self.assertIn(b"remote port forwarding failed", conflict.stderr)
            deadline = time.monotonic() + 42
            while time.monotonic() < deadline:
                with process(self.command) as retry:
                    if self.reconnected(retry, healthy):
                        self.assertIsNone(old.poll())
                        return
                time.sleep(1)
        self.fail("stale SSH listener blocked recovery")

    def reconnected(self, attempt, healthy):
        deadline = time.monotonic() + 3
        while attempt.poll() is None and time.monotonic() < deadline:
            try:
                if probe(self.port) == healthy and attempt.poll() is None:
                    return True
            except OSError:
                time.sleep(0.1)
        return False
