"""Exercise office VM maintenance and gateway switches with a fake listener."""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pytest

from search.operations.deployment import (
    edge_tls_assets,
    edge_tls_cli,
    office_edge,
    office_edge_config,
)

pytestmark = pytest.mark.integration


class VmDowntimeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.marker = self.root / office_edge_config.VM_MAINTENANCE_FILE
        self.origin = "https://search.example.test"
        self.command = ["synthetic-cutover"]
        self.logging = {
            "Type": "local",
            "Config": {"max-size": "10m", "max-file": "3"},
        }
        self.docker = self.enterContext(
            patch.object(office_edge.runtime_docker, "Docker")
        ).return_value
        self.docker.call.side_effect = self.inspect_listener

    def inspect_listener(self, arguments):
        identifier = "f" * 64
        if arguments[0] == "ps":
            return (identifier + "\n").encode()
        self.assertEqual(
            arguments,
            [
                "container",
                "inspect",
                "--format",
                "[{{json .HostConfig.LogConfig}},{{json .Mounts}}]",
                identifier,
            ],
        )
        return json.dumps(
            [
                self.logging,
                [
                    {
                        "Type": "bind",
                        "Source": str(self.root.resolve()),
                        "Destination": edge_tls_assets.DIRECTORY,
                        "RW": False,
                    }
                ],
            ]
        ).encode()

    def vm_cli(self, action, *options):
        argv = [
            "edge_tls.py",
            action,
            "--vm-dir",
            str(self.root),
            *options,
            "--",
            *self.command,
        ]
        error = io.StringIO()
        with patch.object(sys, "argv", argv), redirect_stderr(error):
            result = edge_tls_cli.main()
        return result, error.getvalue().strip()

    def run_downtime(self, restore_at=None):
        office_edge.vm_downtime(
            self.root,
            self.origin,
            self.command,
            restore_at=restore_at,
            ca_file=None,
        )

    def test_enters_before_stop_and_reopens_after_verified_startup(self):
        def preflight(origin, ca_file):
            self.assertEqual((origin, ca_file), (self.origin, None))
            self.assertEqual(self.marker.read_text(), "2099-01-01T00:00:00Z\n")

        def cut_over(command, *, check):
            self.assertEqual(command, self.command)
            self.assertTrue(check)
            verifier.assert_called_once()
            self.assertTrue(self.marker.exists())

        with (
            patch.object(
                office_edge, "_verify_vm_maintenance", side_effect=preflight
            ) as verifier,
            patch.object(office_edge.subprocess, "run", side_effect=cut_over),
        ):
            self.run_downtime("2099-01-01T08:00:00+08:00")
        self.assertFalse(self.marker.exists())

    def test_failed_cutover_keeps_maintenance_until_recovered(self):
        with (
            patch.object(office_edge, "_verify_vm_maintenance"),
            patch.object(office_edge.subprocess, "run") as run,
        ):
            run.side_effect = subprocess.CalledProcessError(1, self.command)
            with self.assertRaises(subprocess.CalledProcessError):
                self.run_downtime()
            self.assertEqual(self.marker.read_text(), "unknown\n")
            run.side_effect = None
            self.run_downtime()
        self.assertFalse(self.marker.exists())

    def test_unconfirmed_vm_refuses_to_begin_the_outage(self):
        connection = Mock()
        response = connection.getresponse.return_value = MagicMock()
        response.__enter__.return_value = response
        response.status = 503
        response.getheader.return_value = None
        with (
            patch.object(
                office_edge, "HTTPSConnection", return_value=connection
            ),
            patch.object(office_edge.subprocess, "run") as run,
            self.assertRaisesRegex(ValueError, "vm_maintenance_not_active"),
        ):
            self.run_downtime()
        run.assert_not_called()
        self.assertTrue(self.marker.exists())

    def test_hot_switch_refuses_each_missing_rotation_option(self):
        for missing in ("max-size", "max-file"):
            with self.subTest(missing=missing):
                value = self.logging["Config"].pop(missing)
                with patch.object(office_edge.subprocess, "run") as run:
                    self.assertEqual(
                        self.vm_cli("vm-switch-gateway"),
                        (1, "vm_listener_logging_policy_invalid"),
                    )
                run.assert_not_called()
                self.logging["Config"][missing] = value
        self.assertFalse(self.marker.exists())

    def test_hot_switch_rechecks_listener_before_completing(self):
        def lose_option(command, *, check):
            self.assertEqual(self.docker.call.call_count, 2)
            self.logging["Config"].pop("max-file")

        with patch.object(office_edge.subprocess, "run") as run:
            self.assertEqual(self.vm_cli("vm-switch-gateway"), (0, ""))
            run.assert_called_once_with(self.command, check=True)
            self.assertEqual(self.docker.call.call_count, 4)
            self.docker.call.reset_mock()
            run.side_effect = lose_option
            self.assertEqual(
                self.vm_cli("vm-switch-gateway"),
                (1, "vm_listener_logging_policy_invalid"),
            )

    def test_legacy_listener_requires_explicit_downtime_rollback(self):
        # Effective LogConfig from the pre-rotation office VM Compose file.
        self.logging = {"Type": "journald", "Config": {"tag": "{{.Name}}"}}
        downtime = ("vm-downtime", "--public-origin", self.origin)
        refused = (1, "vm_listener_logging_policy_invalid")
        with (
            patch.object(office_edge.subprocess, "run") as run,
            patch.object(office_edge, "_verify_vm_maintenance"),
        ):
            self.assertEqual(self.vm_cli("vm-switch-gateway"), refused)
            run.assert_not_called()
            self.assertEqual(self.vm_cli(*downtime), refused)
            self.assertTrue(self.marker.exists())
            self.assertEqual(
                self.vm_cli(*downtime, "--rollback-to-legacy"), (0, "")
            )
            self.assertFalse(self.marker.exists())
            self.logging["Config"]["tag"] = "unexpected"
            self.assertEqual(
                self.vm_cli(*downtime, "--rollback-to-legacy"), refused
            )
            self.assertTrue(self.marker.exists())
