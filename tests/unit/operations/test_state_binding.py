"""Retained binding markers fence ordinary product-state mutations."""

from pathlib import Path
import tempfile
import unittest

from search.operations.state import (
    _admit_operation,
    _locked_store,
    _migration_plan,
)


class RetiredBindingStateTests(unittest.TestCase):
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
                        self.assertRaisesRegex(ValueError, "provider_managed"),
                    ):
                        _admit_operation(store, "start-inference")
                    with (
                        _locked_store(root, create=False) as store,
                        self.assertRaisesRegex(ValueError, "provider_managed"),
                    ):
                        _migration_plan(store, None, None)
                    self.assertEqual(path.read_text(), "preserved marker\n")
                    path.unlink()
