"""Retained binding markers fence ordinary product-state mutations."""

import tempfile
import unittest
from pathlib import Path

import pytest

from search.operations import cli
from search.operations.state import (
    _admit_operation,
    _locked_store,
    _migration_plan,
)

pytestmark = pytest.mark.unit


class RetiredBindingStateTests(unittest.TestCase):
    def test_unsafe_ancestor_refuses_lifecycle_and_model_migration(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary) / "ancestor"
            parent.mkdir()
            intermediate = parent / "private"
            intermediate.mkdir(mode=0o700)
            with _locked_store(intermediate / "state", create=True) as store:
                parent.chmod(0o777)
                with self.assertRaisesRegex(ValueError, "provider_managed"):
                    _admit_operation(store, "check-visibility")
                with self.assertRaisesRegex(ValueError, "namespace_unsafe"):
                    _migration_plan(store, None, None)
                parent.chmod(0o1777)
                _admit_operation(store, "check-visibility")

    def test_retained_markers_refuse_lifecycle_and_model_migration(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with _locked_store(root, create=True):
                pass
            for marker in ("binding-owner.json", "binding-reservation.json"):
                with self.subTest(marker=marker):
                    path = root / marker
                    path.write_text("preserved marker\n")
                    with (
                        _locked_store(root, create=False) as store,
                        self.assertRaises(ValueError) as lifecycle,
                    ):
                        _admit_operation(store, "check-visibility")
                    with (
                        _locked_store(root, create=False) as store,
                        self.assertRaises(ValueError) as migration,
                    ):
                        _migration_plan(store, None, None)
                    for error, command in (
                        (lifecycle, "check-visibility"),
                        (migration, "migrate-model-state"),
                    ):
                        failure = cli._failure_report(error.exception, command)
                        self.assertEqual(
                            failure["error_code"], "legacy_dual_host_state"
                        )
                        self.assertEqual(failure["legacy_state_file"], marker)
                    self.assertEqual(path.read_text(), "preserved marker\n")
                    path.unlink()
