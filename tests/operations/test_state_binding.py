"""Retained binding markers fence ordinary product-state mutations."""

import tempfile
import unittest
from pathlib import Path

from depositarai.operations import cli
from depositarai.operations.state import _admit_operation, _locked_store


class RetiredBindingStateTests(unittest.TestCase):
    def test_unsafe_ancestor_refuses_an_operation(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary) / "ancestor"
            parent.mkdir()
            intermediate = parent / "private"
            intermediate.mkdir(mode=0o700)
            with _locked_store(intermediate / "state", create=True) as store:
                parent.chmod(0o777)
                with self.assertRaisesRegex(ValueError, "provider_managed"):
                    _admit_operation(store)
                parent.chmod(0o1777)
                _admit_operation(store)

    def test_retained_markers_refuse_an_operation(self):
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
                        self.assertRaises(ValueError) as refused,
                    ):
                        _admit_operation(store)
                    failure = cli._failure_report(refused.exception, "sync")
                    self.assertEqual(
                        failure["error_code"], "legacy_dual_host_state"
                    )
                    self.assertEqual(failure["legacy_state_file"], marker)
                    self.assertEqual(path.read_text(), "preserved marker\n")
                    path.unlink()
