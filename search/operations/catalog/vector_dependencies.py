"""Read donor dependencies without changing the catalog data recipe."""

from pathlib import Path

from search.catalog.bundle import CatalogBundle
from search.operations.catalog import execution, reuse, vectors


def _completed_first_pass(root, plan, target):
    history = root / "vector-operations"
    if not history.exists():
        return False
    runs = vectors._history_runs(history, True)
    for run in runs:
        try:
            complete = vectors._host_record(run, "complete.json")
        except FileNotFoundError:
            continue
        if complete.get("pass_number") != 1:
            continue
        recipe = execution.read_record(history, "recipe.json")
        reuse._require(all(recipe.get(k) == v for k, v in target.items()))
        bundle = CatalogBundle.load(
            Path(plan["bundle_path"]),
            expected_manifest_sha256=plan["manifest_sha256"],
        )
        context = {"plan": plan, "bundle": bundle}
        expected = vectors._history_started(
            context,
            {"image_id": complete["admin_image_id"]},
            execution.digest_record(recipe),
            run,
            {},
        )
        result = vectors._history_cleanup(context, run, expected)
        vectors._history_progress(
            {1: result},
            {
                1: expected["expected_before_state_sha256"],
            },
        )
        return True
    return False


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
    reuse._require(type(intent["metadata_sha256"]) is dict)
    reuse._require_hits(hits, intent["metadata_sha256"])
    if not hits or _completed_first_pass(root, plan, target):
        return set()
    return {
        (hit["source_slot"], hit["source_manifest_sha256"]) for hit in hits
    }
