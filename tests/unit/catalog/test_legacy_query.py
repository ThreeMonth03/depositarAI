"""Read Fess v8 evidence emitted by the pinned historical implementation."""

import io
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import pytest

from search.catalog.bundle import CatalogBundle
from search.operations.catalog import connection, execution, query
from search.operations.shared.paths import repository_root
from tests.unit.catalog.test_query import QueryClient

pytestmark = pytest.mark.unit

FESS_V8 = "63c3e04e"


class LegacyQueryTests(unittest.TestCase):
    def test_routed_fess_v8_validates_as_query_authority_and_release_peer(
        self,
    ):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            origin = base / "source"
            origin.mkdir()
            repo = repository_root()
            archive = subprocess.check_output(
                ["git", "archive", FESS_V8, "search", "tests", "scripts"],
                cwd=repo,
                timeout=30,
            )
            with tarfile.open(fileobj=io.BytesIO(archive)) as source:
                source.extractall(origin, filter="data")
            # Run from the archived tree so its packages supply all imports.
            fixture = (
                Path(__file__).with_name("fixtures") / "produce_fess_v8.py"
            )
            producer = Path(shutil.copyfile(fixture, origin / fixture.name))
            subprocess.run(
                [sys.executable, "-SB", str(producer), temp],
                cwd=origin,
                check=True,
                timeout=40,
            )
            self.verify_fixture(base)

    def verify_fixture(self, root):
        fixture = json.loads((root / "fixture.json").read_bytes())
        plan = fixture["plan"]
        bundle = CatalogBundle.load(
            root / fixture["bundle"],
            expected_manifest_sha256=plan["manifest_sha256"],
        )
        snapshot = tuple(fixture["snapshot"])
        client = QueryClient(bundle)
        client.projection.mapping = fixture["mapping"]
        client.projection.rows = fixture["rows"]
        client.access.password = fixture["password"]
        client.access.values = fixture["security"]

        def runner(argv, **_options):
            return subprocess.CompletedProcess(argv, 0, "", "")

        context = {
            "plan": plan,
            "bundle": bundle,
            "root": root,
            "repo": root,
            "source_revision": "e" * 40,
            "client_revision": plan["revision"],
            "compose": fixture["compose"],
            "runner": runner,
        }
        slot = (
            root
            / "catalogs"
            / plan["project"].removeprefix("depositar-ai-catalog-")
        )
        slot.mkdir(mode=0o700, parents=True)
        slot.parent.chmod(0o700)
        execution.write_record(slot, "plan.json", plan)
        with (
            patch.object(
                query,
                "require_clean_revision",
                return_value=context["source_revision"],
            ),
            patch.object(execution, "load_context", return_value=context),
            patch.object(
                execution, "load_images", return_value=fixture["images"]
            ),
            patch.object(execution, "verify_image"),
            patch.object(
                execution, "operation_lock", return_value=nullcontext()
            ),
            patch.object(
                connection, "materials", return_value=("fixture", b"ca")
            ),
        ):
            verified = query.verify_authority(
                context,
                observe_runtime=lambda _: snapshot,
                opensearch_factory=lambda *_: client,
            )
            self.assertNotIn("catalog_revision", verified["catalog_identity"])
