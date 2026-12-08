"""Exercise TLS inventory and both operator commands with local fixtures."""

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from search.operations import cli, config, doctor, state
from search.operations.deployment import edge_tls, tls, tls_expiry
from tests.unit.deployment.test_composition import product


NATIVE_ROLES = {
    "native_public_edge",
    "native_public_entry",
    "native_gateway",
    "native_ca",
}
ORIGIN_ROLES = {"origin_server", "origin_vm_client_ca", "origin_server_ca"}
VM_ROLES = {
    "vm_server",
    "vm_client",
    "vm_origin_ca",
    "vm_office_ca",
    "vm_client_ca",
}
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
        end = tls._openssl(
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
        self.native = self.root / "native"
        self.vm = self.root / "vm"
        self.native.mkdir(mode=0o700)
        self.vm.mkdir(mode=0o700)
        for name, pem in self.certificates.items():
            (self.native / name).write_bytes(pem)
        for name in tls.NATIVE_PEERS:
            self.write_key(self.native / f"{name}.key")

    def write_key(self, path):
        path.write_bytes(KEY_BYTES)
        path.chmod(0o600)

    def write_vm(self, directory):
        for name, source in {
            "server.crt": "native-gateway.pem",
            "client.crt": "public-edge.pem",
            "origin-ca.crt": "ca.pem",
            "office-ca.crt": "ca.pem",
            "vm-ca.crt": "ca.pem",
        }.items():
            (directory / name).write_bytes(self.certificates[source])

    def write_private_json(self, path, value):
        path.write_text(json.dumps(value), encoding="utf-8")
        path.chmod(0o600)

    def configured_product(self):
        paths = {field: self.root / field for field in config.MODEL_ROOT_KEYS}
        for path in paths.values():
            path.mkdir(mode=0o700)
        entry_file = self.root / "entry.json"
        entry_state = self.root / "entry-state"
        entry_state.mkdir(mode=0o700)
        entry = config.NativePublicEntry(
            entry_file,
            "10.253.250.80/29",
            "https://office.example.test:8443",
            self.root / "edge_secret_file",
            self.native,
            "10.253.250.96/29",
            state_root=entry_state,
        )
        raw = {
            "schema_version": 1,
            "state_root": str(entry_state),
            "public_origin": entry.origin,
            "antibot_enabled": True,
            "trusted_proxy_cidrs": [],
            "native_gateway_subnet": entry.subnet,
            "native_gateway_tls": str(self.native),
            "edge_tls_subnet": entry.edge_tls_subnet,
            "network_subnets": {
                "website": "10.253.250.0/28",
                "quota": "10.253.250.16/28",
                "outbound": "10.253.250.32/28",
                "antibot-gateway": "10.253.250.48/28",
            },
        }
        for field in (
            "guest_session_secret_file",
            "antibot_signing_key_file",
            "edge_secret_file",
            "redis_password_file",
        ):
            path = self.root / field
            path.write_text("a" * 64 + "\n", encoding="ascii")
            path.chmod(0o600)
            raw[field] = str(path)
        self.write_private_json(entry_file, raw)
        configured = replace(
            product(),
            state_root=self.root / "product-state",
            native_public_entry=entry,
            **paths,
        )
        self.product_file = self.root / "product.json"
        self.write_private_json(self.product_file, configured.to_dict())
        with state.locked_state(configured, create=True):
            pass
        return configured

    def write_origin(self, configured):
        origin = configured.state_root / edge_tls.STATE
        generation = origin / ("a" * 64)
        origin.mkdir(mode=0o700)
        generation.mkdir(mode=0o700)
        self.write_private_json(
            origin / edge_tls.ACTIVE,
            {
                "generation": generation.name,
                "image": "sha256:" + "b" * 64,
                "network": "c" * 64,
                "container": "d" * 64,
            },
        )
        (generation / "server.crt").write_bytes(
            self.certificates["native-gateway.pem"]
        )
        (generation / "vm-ca.crt").write_bytes(self.certificates["ca.pem"])
        self.write_key(generation / "server.key")
        return origin

    def run_cli(
        self,
        command,
        *,
        tls_status="error",
        tls_code=None,
        local=False,
        public_copy=None,
    ):
        output, errors = io.StringIO(), io.StringIO()
        option = "--vm-local-tls-dir" if local else "--vm-tls-dir"
        options = [option, str(self.vm)]
        if public_copy is not None:
            options += ["--vm-tls-dir", str(public_copy)]
        with (
            redirect_stdout(output),
            redirect_stderr(errors),
            mock.patch.multiple(
                doctor,
                _runtime_checks=mock.DEFAULT,
                _model_checks=mock.DEFAULT,
                _storage_checks=mock.DEFAULT,
                _persistent_storage=mock.DEFAULT,
            ),
        ):
            exit_code = cli.main(
                ["--config", str(self.product_file), command, *options]
            )
        self.assertEqual(errors.getvalue(), "")
        self.assertNotIn(KEY_BYTES.decode().strip(), output.getvalue())
        report = json.loads(output.getvalue())
        if command == "doctor":
            blocked = tls_status == "error"
            self.assertEqual(exit_code, int(blocked))
            self.assertEqual(report["status"], "blocked" if blocked else "ok")
            check = next(
                row for row in report["checks"] if row["name"] == "tls_expiry"
            )
            self.assertEqual(check["status"], tls_status)
            if tls_code is not None:
                self.assertEqual(check["code"], tls_code)
            return check["certificates"]
        self.assertEqual(exit_code, 0)
        return report["tls_expiry"]

    def assert_diagnostic(self, rows, role, code, *, status="error"):
        key_names = {"key_code", "key_status"}
        self.assertEqual(
            {k: v for k, v in rows[role].items() if k not in key_names},
            {
                "role": role,
                "code": code,
                "status": status,
                "expires_at": None,
                "remaining_days": None,
            },
        )

    def assert_key(self, rows, role, code, *, status="error"):
        row = next(row for row in rows if row["role"] == role)
        self.assertEqual(row["key_code"], code)
        self.assertEqual(row["key_status"], status)

    def test_key_missing_from_current_generation(self):
        configured = self.configured_product()
        origin = self.write_origin(configured)
        key = origin / ("a" * 64) / "server.key"
        previous = origin / ("b" * 64)
        previous.mkdir()
        key.rename(previous / key.name)

        rows = tls_expiry.product_expiry(configured)
        self.assert_key(rows, "origin_server", "tls_key_missing")

        # A hard link still associates the key with the previous generation.
        os.link(previous / key.name, key)
        rows = tls_expiry.product_expiry(configured)
        self.assert_key(rows, "origin_server", "tls_key_generation_mismatch")

    def test_key_rejects_symlink_and_non_regular_file(self):
        configured = self.configured_product()
        key = self.native / "public-edge.key"
        key.unlink()
        key.symlink_to("public-entry.key")
        rows = tls_expiry.product_expiry(configured)
        self.assert_key(rows, "native_public_edge", "tls_key_unsafe_path")

        key.unlink()
        os.mkfifo(key, mode=0o600)
        rows = tls_expiry.product_expiry(configured)
        self.assert_key(rows, "native_public_edge", "tls_key_unsafe_path")

    def test_key_rejects_symlink_in_ancestor_path(self):
        configured = self.configured_product()
        entry = configured.native_public_entry
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        entry = replace(entry, tls_directory=alias / self.native.name)
        configured = replace(configured, native_public_entry=entry)
        rows = tls_expiry.product_expiry(configured)
        self.assert_key(rows, "native_gateway", "tls_key_unsafe_path")

    def test_key_rejects_wrong_owner(self):
        configured = self.configured_product()
        lstat = os.lstat

        def other_key_owner(name, **kwargs):
            info = lstat(name, **kwargs)
            if name != "native-gateway.key":
                return info
            fields = list(info)
            fields[4] = os.geteuid() + 1
            return os.stat_result(fields)

        with mock.patch.object(os, "lstat", side_effect=other_key_owner):
            rows = tls_expiry.product_expiry(configured)
        self.assert_key(rows, "native_gateway", "tls_key_wrong_owner")
        self.assert_key(rows, "native_public_entry", "ok", status="ok")

    def test_key_mode_rejects_every_permission_outside_0600(self):
        configured = self.configured_product()
        key = self.native / "public-entry.key"
        for mode, code, status in (
            (0o400, "ok", "ok"),
            (0o600, "ok", "ok"),
            (0o640, "tls_key_unsafe_mode", "error"),
            (0o604, "tls_key_unsafe_mode", "error"),
            (0o700, "tls_key_unsafe_mode", "error"),
            (0o4600, "tls_key_unsafe_mode", "error"),
        ):
            with self.subTest(mode=oct(mode)):
                key.chmod(mode)
                rows = tls_expiry.product_expiry(configured)
                self.assert_key(
                    rows, "native_public_entry", code, status=status
                )

    def test_cli_reports_validate_all_local_key_roles_without_opening_keys(
        self,
    ):
        self.write_origin(self.configured_product())
        generation = self.vm / ("generation-" + "a" * 32)
        generation.mkdir()
        self.write_vm(generation)
        for name in ("server.key", "client.key"):
            self.write_key(generation / name)
        (self.vm / "current").symlink_to(generation.name)
        expected = {
            "native_public_edge",
            "native_public_entry",
            "native_gateway",
            "origin_server",
            "vm_server",
            "vm_client",
        }
        with (
            mock.patch.object(os, "open", wraps=os.open) as os_open,
            mock.patch.object(io, "open", wraps=io.open) as io_open,
            mock.patch("builtins.open", wraps=open) as builtin_open,
        ):
            for command in ("doctor", "status"):
                with self.subTest(command=command):
                    rows = self.run_cli(
                        command, tls_status="warning", local=True
                    )
                    self.assertEqual(
                        {r["role"] for r in rows if "key_code" in r}, expected
                    )
                    for role in expected:
                        self.assert_key(rows, role, "ok", status="ok")
            for opened in (os_open, io_open, builtin_open):
                for call in opened.call_args_list:
                    self.assertFalse(str(call.args[0]).endswith(".key"))

    def test_cli_reports_key_error_alongside_valid_certificate(self):
        self.write_origin(self.configured_product())
        self.write_vm(self.vm)
        (self.native / "native-gateway.key").chmod(0o640)
        for command in ("doctor", "status"):
            with self.subTest(command=command):
                rows = self.run_cli(command, tls_code="tls_key_unsafe_mode")
                row = next(r for r in rows if r["role"] == "native_gateway")
                self.assertEqual(row["status"], "ok")
                self.assertEqual(row["expires_at"], self.deadline.isoformat())
                self.assert_key(rows, "native_gateway", "tls_key_unsafe_mode")

    def test_cli_combines_local_vm_key_checks_with_public_ca_copies(self):
        self.write_origin(self.configured_product())
        self.write_vm(self.vm)
        for name in ("server.key", "client.key"):
            self.write_key(self.vm / name)
        snapshot = self.root / "vm-public"
        snapshot.mkdir()
        for name in ("office-ca.crt", "vm-ca.crt"):
            (self.vm / name).rename(snapshot / name)

        rows = self.run_cli(
            "doctor", tls_status="ok", local=True, public_copy=snapshot
        )
        self.assert_key(rows, "vm_server", "ok", status="ok")
        self.assert_key(rows, "vm_client", "ok", status="ok")
        self.assertTrue(all(row["status"] == "ok" for row in rows))

    def test_vm_local_command_checks_key_metadata_without_product_config(self):
        self.write_vm(self.vm)
        self.write_key(self.vm / "server.key")
        self.write_key(self.vm / "client.key")
        for name in ("office-ca.crt", "vm-ca.crt"):
            (self.vm / name).unlink()
        rows = self.run_vm_inventory(expected_exit=0)
        self.assertEqual(
            {r["role"] for r in rows},
            {"vm_server", "vm_client", "vm_origin_ca"},
        )
        self.assert_key(rows, "vm_server", "ok", status="ok")
        self.assert_key(rows, "vm_client", "ok", status="ok")

        (self.vm / "client.key").unlink()
        rows = self.run_vm_inventory(expected_exit=1)
        self.assert_key(rows, "vm_client", "tls_key_missing")

    def run_vm_inventory(self, *, expected_exit):
        result = subprocess.run(
            [
                sys.executable,
                "-S",
                "-B",
                "scripts/edge_tls.py",
                "inventory-vm",
                "--vm-dir",
                str(self.vm),
            ],
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, expected_exit)
        self.assertEqual(result.stderr, b"")
        self.assertNotIn(KEY_BYTES.strip(), result.stdout)
        return json.loads(result.stdout)["tls_expiry"]

    def test_thresholds_use_exact_utc_duration_and_floor_display_days(self):
        configured = self.configured_product()
        for days, seconds, status, code in (
            (21, 1, "ok", "ok"),
            (21, 0, "warning", "tls_certificate_expiring"),
            (7, 1, "warning", "tls_certificate_expiring"),
            (7, 0, "error", "tls_certificate_expiring"),
            (0, 1, "error", "tls_certificate_expiring"),
            (0, 0, "error", "tls_certificate_expired"),
            (0, -1, "error", "tls_certificate_expired"),
        ):
            with self.subTest(days=days, seconds=seconds):
                remaining = timedelta(days=days, seconds=seconds)
                rows = tls_expiry.product_expiry(
                    configured, now=self.deadline - remaining
                )
                row = next(r for r in rows if r["role"] == "native_gateway")
                self.assertEqual(row["status"], status)
                self.assertEqual(row["code"], code)
                self.assertEqual(row["expires_at"], self.deadline.isoformat())
                self.assertEqual(row["remaining_days"], remaining.days)

    def test_both_cli_reports_include_the_inclusive_thresholds(self):
        self.write_origin(self.configured_product())
        self.write_vm(self.vm)
        for days, status in ((21, "warning"), (7, "error")):
            now = self.deadline - timedelta(days=days)
            with mock.patch.object(
                tls_expiry, "datetime", wraps=datetime
            ) as clock:
                clock.now.return_value = now
                for command in ("doctor", "status"):
                    with self.subTest(command=command, days=days):
                        rows = self.run_cli(command, tls_status=status)
                        row = next(
                            r for r in rows if r["role"] == "native_gateway"
                        )
                        self.assertEqual(row["status"], status)
                        self.assertEqual(row["remaining_days"], days)
                        self.assertEqual(
                            row["expires_at"], self.deadline.isoformat()
                        )

    def test_vm_public_snapshot_and_ca_bundle(self):
        configured = self.configured_product()
        self.write_origin(configured)
        selected = self.vm / ("generation-" + "a" * 32)
        selected.mkdir()
        self.write_vm(selected)
        self.write_key(selected / "server.key")
        (self.vm / "current").symlink_to(selected.name)
        with (selected / "origin-ca.crt").open("ab") as stream:
            stream.write(self.certificates["ca.pem"])
        rows = tls_expiry.product_expiry(configured, self.vm)
        self.assertEqual(
            {row["role"] for row in rows},
            NATIVE_ROLES
            | ORIGIN_ROLES
            | VM_ROLES
            | {"vm_origin_ca_chain_2", "origin_server_ca_chain_2"},
        )
        self.assertTrue(all(row["status"] == "ok" for row in rows))
        for role in ("vm_server", "vm_client"):
            self.assert_key(
                rows, role, "tls_key_vm_unavailable", status="warning"
            )

    def test_missing_vm_snapshot_warns_for_each_remote_role(self):
        configured = self.configured_product()
        self.write_origin(configured)
        rows = {r["role"]: r for r in tls_expiry.product_expiry(configured)}
        self.assertEqual(set(rows), NATIVE_ROLES | ORIGIN_ROLES | VM_ROLES)
        for role in VM_ROLES | {"origin_server_ca"}:
            self.assert_diagnostic(
                rows, role, "tls_vm_inventory_unavailable", status="warning"
            )

    def test_active_origin_is_inventoried_without_office_profile(self):
        configured = self.configured_product()
        self.write_origin(configured)
        configured = replace(configured, native_public_entry=None)
        rows = {r["role"]: r for r in tls_expiry.product_expiry(configured)}
        self.assertEqual(set(rows), ORIGIN_ROLES | VM_ROLES)
        self.assertEqual(rows["origin_server"]["status"], "ok")

    def test_doctor_and_status_report_missing_invalid_and_unreadable_files(
        self,
    ):
        configured = self.configured_product()
        self.write_origin(configured)
        self.write_vm(self.vm)
        (self.vm / "origin-ca.crt").unlink()
        (self.native / "public-edge.pem").write_bytes(b"internal.example.test")
        (self.native / "public-entry.pem").unlink()
        (self.native / "public-entry.pem").symlink_to("fixture-private.key")
        for command in ("doctor", "status"):
            with self.subTest(command=command):
                rows = {r["role"]: r for r in self.run_cli(command)}
                self.assertEqual(
                    set(rows), NATIVE_ROLES | ORIGIN_ROLES | VM_ROLES
                )
                self.assertEqual(rows["origin_server"]["status"], "ok")
                self.assert_diagnostic(
                    rows, "origin_server_ca", "tls_certificate_missing"
                )
                self.assert_diagnostic(
                    rows, "native_public_edge", "tls_certificate_invalid"
                )
                self.assert_diagnostic(
                    rows, "native_public_entry", "tls_certificate_unreadable"
                )
                serialized = json.dumps(rows)
                for secret in (
                    str(self.root),
                    "fixture-private.key",
                    "internal.example.test",
                ):
                    self.assertNotIn(secret, serialized)

    def test_doctor_and_status_report_selector_failures_for_every_role(self):
        origin = self.write_origin(self.configured_product())
        (origin / edge_tls.ACTIVE).write_text("[" * 2500, encoding="ascii")
        selector = self.vm / "current"
        for target, code in (
            ("generation-" + "b" * 32, "tls_inventory_missing"),
            ("../private.key", "tls_inventory_invalid"),
        ):
            selector.symlink_to(target)
            for command in ("doctor", "status"):
                with self.subTest(command=command, code=code):
                    rows = {r["role"]: r for r in self.run_cli(command)}
                    self.assertEqual(
                        set(rows), NATIVE_ROLES | ORIGIN_ROLES | VM_ROLES
                    )
                    for role in VM_ROLES | {"origin_server_ca"}:
                        self.assert_diagnostic(rows, role, code)
                    for role in {"origin_server", "origin_vm_client_ca"}:
                        self.assert_diagnostic(
                            rows, role, "tls_inventory_invalid"
                        )
            selector.unlink()
