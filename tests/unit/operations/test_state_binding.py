"""Retained binding markers fence ordinary product-state mutations."""

from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from search.operations import cli, config
from search.operations.state import (
    _admit_operation,
    _locked_store,
    _migration_plan,
)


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

    def test_model_migration_cli_identifies_retained_reservation(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with _locked_store(root, create=True):
                pass
            (root / "binding-reservation.json").touch()
            stderr = io.StringIO()
            with (
                patch.object(
                    config,
                    "load_config",
                    return_value=config.ProductConfig(
                        2, root, root, root, root, None
                    ),
                ),
                redirect_stderr(stderr),
            ):
                result = cli.main(
                    [
                        "--config",
                        "product.json",
                        "migrate-model-state",
                        "--rollback",
                    ]
                )
            self.assertEqual(result, 1)
            failure = json.loads(stderr.getvalue())
            self.assertEqual(failure["error_code"], "legacy_dual_host_state")
            self.assertEqual(
                failure["legacy_state_file"], "binding-reservation.json"
            )
