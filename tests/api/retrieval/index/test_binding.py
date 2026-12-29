"""Check binding ownership, size and catalog identity."""

import json
import tempfile
from pathlib import Path

from depositarai.api.retrieval import index
from depositarai.api.shared.setup_errors import SetupError
from depositarai.conditions import index_fields
from tests.api.retrieval.fixtures.index import BINDING, INDEX, IndexCase


class IndexBoundaryTests(IndexCase):
    def test_binding_is_bounded_owned_file_not_user_chosen_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "binding"
            value = {
                **BINDING,
                "manifest_sha256": "b" * 64,
                "bundle_id": "a" * 64,
                "projection_schema": index_fields.VERSION,
            }
            path.write_text(json.dumps(value))
            path.chmod(0o600)
            self.assertEqual(index.load_binding(path, self.bundle), value)
            path.write_text(json.dumps(value).ljust(4096))
            self.assertEqual(index.load_binding(path, self.bundle), value)
            path.chmod(0o644)
            with self.assertRaises(SetupError):
                index.load_binding(path, self.bundle)
            path.chmod(0o600)
            for change, message in (
                ({"index": "fess.20260917120000"}, "index: expected"),
                ({"index": "*"}, "index: expected"),
                ({"index": INDEX + "/_bulk"}, "index: expected"),
                ({"username": "depositar_filtered"}, "username: expected"),
                ({"username": None}, "username: expected"),
                ({"bundle_id": "c" * 64}, "bundle_id: expected " + "a" * 64),
                ({"manifest_sha256": "c" * 64}, "manifest_sha256: expected b"),
                ({"projection_schema": 0}, "projection_schema: expected"),
                ({"password": "geheim"}, "expected the keys bundle_id, index"),
            ):
                path.write_text(json.dumps({**value, **change}))
                with self.assertRaisesRegex(
                    SetupError, "^index binding: " + message
                ):
                    index.load_binding(path, self.bundle)
            del value["username"]
            path.write_text(json.dumps(value))
            with self.assertRaisesRegex(SetupError, "expected the keys"):
                index.load_binding(path, self.bundle)
            path.write_text("x" * 4097)
            with self.assertRaises(ValueError):
                index.load_binding(path, self.bundle)
