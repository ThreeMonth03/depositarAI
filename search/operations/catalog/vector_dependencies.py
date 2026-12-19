"""Read donor dependencies without changing the catalog data recipe."""

from collections.abc import Mapping
from pathlib import Path

from search.catalog.bundle import CatalogBundle
from search.operations.catalog import execution, reuse


def _completed_first_pass(root, plan, target):
    history = root / "vector-operations"
    if not history.exists():
        return False
    ready = root / "query-access" / "ready.json"
    try:
        record, _ = reuse._read(ready)
    except FileNotFoundError:
        return False
    recipe, digest = reuse._read(history / "recipe.json")
    reuse._require(all(recipe.get(k) == v for k, v in target.items()))
    bundle = CatalogBundle.load(
        Path(plan["bundle_path"]),
        expected_manifest_sha256=plan["manifest_sha256"],
    )
    identity = execution.catalog_identity({"plan": plan, "bundle": bundle})
    reuse._require(record["identity"]["recipe_sha256"] == digest)
    reuse._query_proof(
        root, identity, record, record["identity"]["vectors_sha256"]
    )
    return True


def _valid_hit(hit: object, documents: Mapping[str, object]) -> bool:
    return (
        type(hit) is dict
        and set(hit)
        == {
            "dataset_id",
            "source_slot",
            "source_manifest_sha256",
            "source_dataset_id",
            "record_sha256",
        }
        and type(hit["dataset_id"]) is str
        and hit["dataset_id"] in documents
        and type(hit["source_dataset_id"]) is str
        and type(hit["source_slot"]) is str
        and reuse.SLOT.fullmatch(hit["source_slot"]) is not None
        and all(
            type(hit[key]) is str and reuse.SHA256.fullmatch(hit[key])
            for key in ("source_manifest_sha256", "record_sha256")
        )
    )


def _require_hits(hits: object, documents: object) -> None:
    if (
        type(documents) is not dict
        or type(hits) is not list
        or len(hits) > len(documents)
        or not all(_valid_hit(hit, documents) for hit in hits)
    ):
        raise reuse.RuntimeError("catalog_vector_reuse_evidence_invalid")
    datasets = [hit["dataset_id"] for hit in hits]
    reuse._require(datasets == sorted(set(datasets)))


def unfinished_donors(root, plan):
    """Return slot/digest pairs needed to resume a zero-pass vector build.

    Callers exclude catalogs with a verified stop receipt. A completed seed
    still needs its donors until the first journaled vector pass is durable.
    """
    try:
        intent, _ = reuse._read(root / "vector-reuse" / "started.json")
    except FileNotFoundError:
        return set()
    target = intent["target"]
    reuse._require(
        intent["schema_version"] == 1
        and all(
            target[key] == plan[key]
            for key in (
                "project",
                "revision",
                "manifest_sha256",
                "compose_sha256",
                "security_material_sha256",
            )
        )
        and Path(plan["bundle_path"]).name == "sha256-" + target["bundle_id"]
    )
    hits = intent["hits"]
    _require_hits(hits, intent["metadata_sha256"])
    if not hits or _completed_first_pass(root, plan, target):
        return set()
    return {
        (hit["source_slot"], hit["source_manifest_sha256"]) for hit in hits
    }
