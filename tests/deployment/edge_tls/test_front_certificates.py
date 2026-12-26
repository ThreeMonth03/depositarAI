"""Exercise the machine in front certificate inventory with local fixtures."""

import io
import json
import os
import ssl
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from depositarai.operations.deployment import front_certificates, tls
from scripts.operations import heartbeat

VM_ROLES = {"vm_server", "vm_client", "vm_origin_ca", "vm_office_ca"}
KEY_BYTES = b"synthetic-private-key-fixture-do-not-report\n"


class TLSExpiryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        root = Path(temporary.name)
        ca, issued = root / "ca", root / "issued"
        tls.create_ca(ca, days=90)
        tls.issue_generation(ca, issued, tls.NATIVE_PEERS, days=30)
        cls.certificates = {
            path.name: path.read_bytes() for path in issued.glob("*.pem")
        }
        short = root / "short"
        tls.issue_generation(ca, short, tls.NATIVE_PEERS, days=3)
        cls.short = (short / "public-edge.pem").read_bytes()
        cls.short_end = tls.openssl.expiry(cls.short)
        end = tls.openssl.run(
            "x509", "-in", issued / "native-gateway.pem", "-noout", "-enddate"
        )
        cls.deadline = datetime.fromtimestamp(
            ssl.cert_time_to_seconds(end.decode().strip().split("=", 1)[1]),
            timezone.utc,
        )

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.vm = self.root / "vm"
        self.vm.mkdir(mode=0o700)

    def write_key(self, path):
        path.write_bytes(KEY_BYTES)
        path.chmod(0o600)

    def write_vm(self, directory, *, keys=True):
        for name, source in {
            "server.crt": "native-gateway.pem",
            "client.crt": "public-edge.pem",
            "origin-ca.crt": "ca.pem",
            "office-ca.crt": "ca.pem",
        }.items():
            (directory / name).write_bytes(self.certificates[source])
        if keys:
            for name in ("server.key", "client.key"):
                self.write_key(directory / name)

    def select_generation(self):
        generation = self.vm / ("generation-" + "a" * 32)
        generation.mkdir()
        (self.vm / "current").symlink_to(generation.name)
        return generation

    def rows(self):
        return {
            row["role"]: row
            for row in front_certificates.front_proxy_expiry(self.vm)
        }

    def assert_diagnostic(self, rows, role, code):
        key_names = {"key_code", "key_status"}
        self.assertEqual(
            {k: v for k, v in rows[role].items() if k not in key_names},
            {
                "role": role,
                "code": code,
                "status": "error",
                "expires_at": None,
                "remaining_days": None,
            },
        )

    def assert_key(self, role, code):
        row = self.rows()[role]
        self.assertEqual(row["key_code"], code)
        self.assertEqual(row["key_status"], "ok" if code == "ok" else "error")

    def test_website_watches_the_selected_generation(self):
        selected = self.select_generation()
        self.write_vm(selected, keys=False)
        pages = {
            "/healthz": (200, "", b'{"status":"ok"}'),
            "": (
                200,
                "",
                b'<div id="root"></div><script src="/assets/a.js"></script>'
                b'<link href="/assets/a.css">',
            ),
            "/assets/a.js": (200, "text/javascript", b"js"),
            "/assets/a.css": (200, "text/css", b"css"),
        }
        with (
            mock.patch.dict(
                os.environ, EDGE_TLS_VM_DIR=str(self.vm), HEARTBEAT_SITE="site"
            ),
            mock.patch.object(heartbeat, "fetch") as fetch,
            mock.patch.object(front_certificates, "datetime") as clock,
        ):
            fetch.side_effect = lambda url, **_: pages[
                url.removeprefix("site")
            ]
            for role, name in (
                ("vm_client", "client.crt"),
                ("vm_client_chain_2", "client.crt"),
                ("vm_server", "server.crt"),
                ("vm_origin_ca", "origin-ca.crt"),
                ("vm_office_ca", "office-ca.crt"),
            ):
                with self.subTest(role=role):
                    path = selected / name
                    old = path.read_bytes()
                    prefix = old if role.endswith("_2") else b""
                    path.write_bytes(prefix + self.short)
                    clock.now.return_value = self.short_end - timedelta(days=3)
                    self.assertEqual(
                        heartbeat.check_website(),
                        f"tls_certificate_expiring:{role}",
                    )
                    clock.now.return_value = self.short_end + timedelta(
                        hours=1
                    )
                    self.assertEqual(
                        heartbeat.check_website(),
                        f"tls_certificate_expired:{role}",
                    )
                    path.write_bytes(old)
            (selected / "client.crt").write_bytes(self.short)
            replacement = self.vm / ("generation-" + "b" * 32)
            replacement.mkdir()
            self.write_vm(replacement, keys=False)
            self.assertEqual(
                heartbeat.check_website(), "tls_certificate_expired:vm_client"
            )
            (self.vm / "current").unlink()
            (self.vm / "current").symlink_to(replacement.name)
            self.assertEqual(heartbeat.check_website(), "ok")

    def test_key_missing_from_current_generation(self):
        current = self.select_generation()
        previous = self.vm / ("generation-" + "b" * 32)
        previous.mkdir()
        self.write_vm(current, keys=False)
        key = current / "server.key"
        self.write_key(previous / key.name)
        self.assert_key("vm_server", "tls_key_missing")

        # A hard link still associates the key with the previous generation.
        os.link(previous / key.name, key)
        self.assert_key("vm_server", "tls_key_generation_mismatch")

    def test_key_rejects_symlink_and_non_regular_file(self):
        self.write_vm(self.vm)
        key = self.vm / "client.key"
        key.unlink()
        key.symlink_to("server.key")
        self.assert_key("vm_client", "tls_key_unsafe_path")

        key.unlink()
        os.mkfifo(key, mode=0o600)
        self.assert_key("vm_client", "tls_key_unsafe_path")

    def test_symlink_in_ancestor_path_is_rejected(self):
        self.write_vm(self.vm)
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        self.vm = alias / self.vm.name
        rows = self.rows()
        self.assertEqual(set(rows), VM_ROLES)
        self.assertTrue(all(row["status"] == "error" for row in rows.values()))

    def test_key_rejects_wrong_owner(self):
        self.write_vm(self.vm)
        lstat = os.lstat

        def other_key_owner(name, **kwargs):
            info = lstat(name, **kwargs)
            if name != "client.key":
                return info
            fields = list(info)
            fields[4] = os.geteuid() + 1
            return os.stat_result(fields)

        with mock.patch.object(os, "lstat", side_effect=other_key_owner):
            self.assert_key("vm_client", "tls_key_wrong_owner")
            self.assert_key("vm_server", "ok")

    def test_key_mode_rejects_every_permission_outside_0600(self):
        self.write_vm(self.vm)
        for mode, code in (
            (0o400, "ok"),
            (0o600, "ok"),
            (0o640, "tls_key_unsafe_mode"),
            (0o604, "tls_key_unsafe_mode"),
            (0o700, "tls_key_unsafe_mode"),
            (0o4600, "tls_key_unsafe_mode"),
        ):
            with self.subTest(mode=oct(mode)):
                (self.vm / "server.key").chmod(mode)
                self.assert_key("vm_server", code)

    def test_inventory_never_opens_a_private_key(self):
        self.write_vm(self.select_generation())
        with (
            mock.patch.object(os, "open", wraps=os.open) as os_open,
            mock.patch.object(io, "open", wraps=io.open) as io_open,
            mock.patch("builtins.open", wraps=open) as builtin_open,
        ):
            self.assert_key("vm_server", "ok")
            self.assert_key("vm_client", "ok")
        self.assertTrue(os_open.called)
        for opened in (os_open, io_open, builtin_open):
            for call in opened.call_args_list:
                self.assertFalse(str(call.args[0]).endswith(".key"))

    def run_inventory(self, *, expected_exit):
        result = subprocess.run(
            [
                sys.executable,
                "-S",
                "-B",
                "scripts/depositarai.py",
                "edge-tls",
                "inventory-front-machine",
                "--front-machine-dir",
                str(self.vm),
            ],
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, expected_exit)
        self.assertEqual(result.stderr, b"")
        self.assertNotIn(KEY_BYTES.strip(), result.stdout)
        self.assertNotIn(str(self.root).encode(), result.stdout)
        rows = json.loads(result.stdout)["tls_expiry"]
        return {row["role"]: row for row in rows}

    def test_command_fails_for_a_key_error_beside_a_valid_certificate(self):
        self.write_vm(self.vm)
        self.assertEqual(set(self.run_inventory(expected_exit=0)), VM_ROLES)

        (self.vm / "server.key").chmod(0o640)
        row = self.run_inventory(expected_exit=1)["vm_server"]
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["expires_at"], self.deadline.isoformat())
        self.assertEqual(row["key_code"], "tls_key_unsafe_mode")

    def test_folder_without_the_front_machine_ca_is_an_error(self):
        self.write_vm(self.vm)
        row = self.run_inventory(expected_exit=0)["vm_office_ca"]
        self.assertGreater(row["remaining_days"], 80)
        self.assertNotIn("key_code", row)

        (self.vm / "office-ca.crt").unlink()
        self.assertEqual(front_certificates.website_check(str(self.vm)), "ok")
        rows = self.run_inventory(expected_exit=1)
        self.assertEqual(set(rows), VM_ROLES)
        self.assert_diagnostic(rows, "vm_office_ca", "tls_certificate_missing")

    def test_thresholds_use_exact_utc_duration_and_floor_display_days(self):
        self.write_vm(self.vm)
        for days, seconds, status, code in (
            (21, 1, "ok", "ok"),
            (21, 0, "warning", "tls_certificate_expiring"),
            (7, 1, "warning", "tls_certificate_expiring"),
            (7, 0, "error", "tls_certificate_expiring"),
            (0, 1, "error", "tls_certificate_expiring"),
            (0, 0, "error", "tls_certificate_expired"),
            (0, -1, "error", "tls_certificate_expired"),
        ):
            remaining = timedelta(days=days, seconds=seconds)
            with (
                self.subTest(days=days, seconds=seconds),
                mock.patch.object(
                    front_certificates, "datetime", wraps=datetime
                ) as clock,
            ):
                clock.now.return_value = self.deadline - remaining
                row = self.rows()["vm_server"]
                self.assertEqual(row["status"], status)
                self.assertEqual(row["code"], code)
                self.assertEqual(row["expires_at"], self.deadline.isoformat())
                self.assertEqual(row["remaining_days"], remaining.days)

    def test_each_certificate_in_a_ca_bundle_has_its_own_row(self):
        selected = self.select_generation()
        self.write_vm(selected)
        with (selected / "origin-ca.crt").open("ab") as stream:
            stream.write(self.certificates["ca.pem"])
        rows = self.rows()
        self.assertEqual(set(rows), VM_ROLES | {"vm_origin_ca_chain_2"})
        self.assertTrue(all(row["status"] == "ok" for row in rows.values()))

    def test_missing_invalid_and_unreadable_certificates_are_errors(self):
        self.write_vm(self.vm)
        (self.vm / "origin-ca.crt").unlink()
        (self.vm / "server.crt").write_bytes(b"internal.example.test")
        (self.vm / "client.crt").unlink()
        (self.vm / "client.crt").symlink_to("fixture-private.key")
        rows = self.run_inventory(expected_exit=1)
        for role, code in (
            ("vm_origin_ca", "tls_certificate_missing"),
            ("vm_server", "tls_certificate_invalid"),
            ("vm_client", "tls_certificate_unreadable"),
        ):
            self.assert_diagnostic(rows, role, code)
        self.assertNotIn("fixture-private.key", json.dumps(rows))
        self.assertNotIn("internal.example.test", json.dumps(rows))

    def test_a_broken_generation_selector_fails_every_role(self):
        for target, code, key_code in (
            (
                "generation-" + "b" * 32,
                "tls_inventory_missing",
                "tls_key_inventory_missing",
            ),
            (
                "../private.key",
                "tls_inventory_invalid",
                "tls_key_inventory_invalid",
            ),
        ):
            selector = self.vm / "current"
            selector.symlink_to(target)
            with self.subTest(code=code):
                rows = self.run_inventory(expected_exit=1)
                self.assertEqual(set(rows), VM_ROLES)
                for role in VM_ROLES:
                    self.assert_diagnostic(rows, role, code)
                self.assertEqual(rows["vm_server"]["key_code"], key_code)
            selector.unlink()


if __name__ == "__main__":
    unittest.main()
