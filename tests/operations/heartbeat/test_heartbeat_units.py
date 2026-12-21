"""Exercise heartbeat unit operations with an isolated user directory."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from search.operations.heartbeat import units

pytestmark = pytest.mark.unit


class HeartbeatUnitTests(unittest.TestCase):
    def test_missing_install_units_leave_existing_timer_running(self):
        with (
            TemporaryDirectory() as directory,
            patch.object(units, "_systemctl") as systemctl,
        ):
            root = Path(directory).resolve()
            name = units.HOST_UNIT
            unit_root = root / "systemd" / "user"
            unit_root.mkdir(parents=True)
            unit_files = units.render(
                name, ("fixture",), 60, 5, check_name="fixture"
            )
            for filename, data in unit_files.items():
                (unit_root / filename).write_bytes(data)

            with self.assertRaisesRegex(
                ValueError, "^heartbeat_install_failed$"
            ):
                units.configure("install", root, name)

            systemctl.assert_not_called()
            for filename, data in unit_files.items():
                self.assertEqual((unit_root / filename).read_bytes(), data)
