"""Emit query evidence using tests from the archived Fess v8 tree."""

import json
import shutil
import sys
from pathlib import Path

from tests.unit.catalog.test_vectors import DurableVectorHistoryTests

from search.operations.catalog import execution, vectors
from search.planning import index_filters
from tests.test_validate_catalog_compose import valid_config
from tests.unit.catalog.test_query import CatalogQueryTests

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
images = {
    role: {"image_id": "sha256:" + cid}
    for role, cid in q.runtime["container_ids"].items()
}
overlay = {
    "services": {
        role: {"image": entry["image_id"]} for role, entry in images.items()
    }
}
q.runtime.update(
    status="running",
    image_ids={k: v["image_id"] for k, v in images.items()},
    image_lock_sha256=execution.digest_record(overlay),
    images_sha256=execution.digest_record({"images": images}),
)
for name, value in (
    ("images", {"images": images}),
    ("image-lock", overlay),
    ("runtime", q.runtime),
):
    execution.write_record(h.root, name + ".json", value)
q.runtime_mock.return_value = q.runtime, images
q.gate_mock.return_value = vectors._complete_evidence(h.context, q.runtime)
report = q.provision()
assert report["projection_schema"] == "time-format-v8"
for name in (
    "vector-operations",
    "admin-operations",
    "query-operations",
    "query-access",
):
    shutil.copytree(h.root / name, out / name)
for name in (
    "runtime.json",
    "images.json",
    "image-lock.json",
    "admin-image.json",
):
    shutil.copy2(h.root / name, out)
shutil.copytree(h.built.path, out / h.built.path.name)
(out / "fixture.json").write_text(
    json.dumps(
        {
            "plan": h.context["plan"],
            "compose": h.context["compose"],
            "bundle": h.built.path.name,
            "images": images,
            "mapping": q.client.projection.mapping,
            "rows": q.client.projection.rows,
            "snapshot": q.snapshot(None, None, include_snapshot=True),
            "password": q.client.access.password,
            "security": q.client.access.values,
        }
    )
)
