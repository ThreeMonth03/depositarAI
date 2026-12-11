"""Read Fess v8 evidence emitted by the pinned historical implementation."""

from contextlib import ExitStack, nullcontext
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from search.catalog.bundle import CatalogBundle
from search.operations.catalog import connection, execution, query
from search.operations.deployment.release import peer
from tests.unit.catalog.test_query import QueryClient


FESS_V8 = "63c3e04e"
PRODUCE = """
import json
from pathlib import Path
import shutil
import sys
from search.operations.catalog import execution, vectors
from search.planning import index_filters
from tests.unit.catalog.test_query import CatalogQueryTests
from tests.unit.catalog.test_vectors import DurableVectorHistoryTests
from tests.test_validate_catalog_compose import valid_config

out = Path(sys.argv[1])
assert index_filters.VERSION == "time-format-v8"
h = DurableVectorHistoryTests()
h.setUp()
h.context["compose"] = valid_config()
h.readonly_admin_evidence()
h.run_pass(1)
h.run_pass(2)

q = CatalogQueryTests()
q.bundle = h.built.bundle
q.setUp()
q.context = {**h.context, "repo": out}
q.runtime.update(execution.catalog_identity(h.context))
images = {role: {"image_id": "sha256:" + cid} for role, cid in
          q.runtime["container_ids"].items()}
overlay = {"services": {role: {"image": entry["image_id"]}
                        for role, entry in images.items()}}
q.runtime.update(status="running", image_ids={k:v["image_id"] for k,v in
    images.items()}, image_lock_sha256=execution.digest_record(overlay),
    images_sha256=execution.digest_record({"images": images}))
for name, value in (("images", {"images": images}), ("image-lock", overlay),
                    ("runtime", q.runtime)):
    execution.write_record(h.root, name + ".json", value)
q.runtime_mock.return_value = q.runtime, images
q.gate_mock.return_value = vectors._complete_evidence(h.context, q.runtime)
report = q.provision()
assert report["projection_schema"] == "time-format-v8"
for name in ("vector-operations", "admin-operations", "query-operations",
             "query-access"):
    shutil.copytree(h.root / name, out / name)
for name in ("runtime.json", "images.json", "image-lock.json",
             "admin-image.json"):
    shutil.copy2(h.root / name, out)
shutil.copytree(h.built.path, out / h.built.path.name)
(out / "fixture.json").write_text(json.dumps({
    "plan": h.context["plan"], "compose": h.context["compose"],
    "bundle": h.built.path.name, "images": images,
    "mapping": q.client.projection.mapping, "rows": q.client.projection.rows,
    "snapshot": q.snapshot(None, None, include_snapshot=True),
    "password": q.client.access.password, "security": q.client.access.values,
}))
"""


class LegacyQueryTests(unittest.TestCase):
    def test_routed_fess_v8_validates_as_query_authority_and_release_peer(
        self,
    ):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            origin = base / "source"
            origin.mkdir()
            repo = Path(__file__).resolve().parents[3]
            archive = subprocess.check_output(
                ["git", "archive", FESS_V8, "search", "tests", "scripts"],
                cwd=repo,
                timeout=30,
            )
            with tarfile.open(fileobj=io.BytesIO(archive)) as source:
                source.extractall(origin, filter="data")
            subprocess.run(
                [sys.executable, "-SB", "-c", PRODUCE, temp],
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

        context = dict(
            plan=plan,
            bundle=bundle,
            root=root,
            repo=root,
            source_revision="e" * 40,
            client_revision=plan["revision"],
            compose=fixture["compose"],
            runner=runner,
        )
        lease = {
            "catalog_project": plan["project"],
            "bundle_id": bundle.bundle_id,
            "manifest_sha256": bundle.manifest_sha256,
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
                execution,
                "operation_lock",
                return_value=nullcontext(lambda: None),
            ),
            patch.object(
                connection, "materials", return_value=("fixture", b"ca")
            ),
            ExitStack() as stack,
        ):
            verified = query.verify_authority(
                context,
                observe_runtime=lambda _: snapshot,
                opensearch_factory=lambda *_: client,
            )
            docker = SimpleNamespace(
                inspect=lambda identifier: {"Id": identifier}
            )
            catalog = peer.catalogs(
                SimpleNamespace(state_root=root),
                stack,
                docker,
                {**context, "plan": {"project": "direct-catalog"}},
            )(lease, {})
            self.assertEqual(verified, catalog.authority)
            self.assertNotIn("catalog_revision", verified["catalog_identity"])
            for missing in (
                next((root / "vector-operations").glob("*/container.json")),
                root / "admin-operations" / ("9" * 32 + "-complete.json"),
            ):
                backup = root / "removed-receipt.json"
                missing.rename(backup)
                with self.assertRaisesRegex(
                    peer.PeerError, "^release_peer_catalog_changed$"
                ):
                    catalog.recheck()
                backup.rename(missing)
