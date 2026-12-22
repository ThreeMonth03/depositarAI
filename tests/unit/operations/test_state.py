"""Verify the operation-lock capability of a state store."""

import tempfile
import unittest
from pathlib import Path

import pytest

from search.operations.state import StateStore, _locked_store

pytestmark = pytest.mark.unit


class StateStoreLockTests(unittest.TestCase):
    def test_directory_descriptor_alone_does_not_prove_operation_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with _locked_store(root, create=True) as locked:
                locked.verify_lock()
                unlocked = StateStore(root, locked.fd)
                with self.assertRaisesRegex(
                    ValueError, "product_state_lock_changed"
                ):
                    unlocked.verify_lock()
