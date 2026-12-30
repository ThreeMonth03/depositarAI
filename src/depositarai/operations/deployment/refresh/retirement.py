"""Remove the previous standby before staging a new candidate."""

import re
import shutil
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from depositarai.catalog.index_name import GENERATION
from depositarai.catalog.policy import bundle_recipe_version
from depositarai.operations.catalog import access
from depositarai.operations.metadata_sync.storage import bundle_manifest

from . import difference
from . import status as refresh_status
from .cluster import (
    Cluster,
    check,
)
from .preflight import admin, catalog_index_name
from .record import FIRST_SLOTS, RefreshStateError, api_name
from .recovery import ROLLOUT_TIMEOUT_MARGIN, idle_api, retired_slot


def review(
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    active_recipe: int | None,
):
    """Check the last way back before downloading another catalog."""
    if retired_slot(cfg, state) is None or state.get("previous_unserved"):
        return None
    previous = state["previous"]
    manifest = bundle_manifest(
        previous["bundle_path"],
        previous["manifest"],
        RefreshStateError("k3s_refresh_previous_manifest_changed"),
    )
    previous_recipe = bundle_recipe_version(
        manifest["builder"]["source_sha256"]
    )
    # After a return, the rejected copy can be newer than the serving one.
    if previous_recipe is not None and (
        active_recipe is None or previous_recipe >= active_recipe
    ):
        return None
    return difference.review_retirement(
        cfg["root"], previous, state["active"], previous_recipe, active_recipe
    )


def retire(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    save: Callable[[], None],
    progress: refresh_status.Progress,
):
    if "retiring" in state:
        check("pending" not in state)
        previous = state["retiring"]
    else:
        if retired_slot(cfg, state) is None:
            return
        previous = state["previous"]
    active = state["active"]
    slot = previous["slot"]
    check(re.fullmatch(GENERATION, slot) and previous["generation"] == slot)
    index = catalog_index_name(previous)
    check(slot not in FIRST_SLOTS)
    check(index != catalog_index_name(cfg["seed"]))
    protected = [active]
    if "retiring" in state and state.get("previous"):
        protected.append(state["previous"])
    for kept in protected:
        check(slot != kept["slot"] and index != catalog_index_name(kept))
    cluster.verify_route(active, state["service_uid"])
    if "retiring" not in state:
        # Older readers only offer the slot under "previous".
        state["retiring"] = state.pop("previous")
        state.pop("previous_unserved", None)
        save()
    _delete(cluster, cfg, state, progress, slot, index)
    del state["retiring"]
    save()


def _delete(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    progress: refresh_status.Progress,
    slot: str,
    index: str,
):
    previous = state["retiring"]
    prior = progress.idle_api
    if previous.get("idle_retry"):
        # Keep cleanup marked failed until foreground deletion verifies drain.
        progress.idle_api = "failed"
        idle_api(cluster, state, slot, progress, wait=False)
    target = api_name(slot)
    cluster.call(
        "delete",
        "deployment",
        target,
        "--ignore-not-found",
        "--cascade=foreground",
        "-o",
        "name",
        kubectl_timeout_margin=ROLLOUT_TIMEOUT_MARGIN,
    )
    check(not cluster.pods(slot))
    if previous.get("idle_retry"):
        # The deleted slot holds no requests, even if its scale retry failed.
        progress.idle_api = "failed" if prior == "failed" else "ok"
    for kind in ("configmap", "secret"):
        # Waiting would read the object, and this user may not read Secrets.
        cluster.call(
            "delete", kind, target, "--ignore-not-found", "--wait=false"
        )
    client = admin(
        cluster, cfg, cluster.peer("opensearch-search"), retired_index=index
    )
    access.remove_user(client, index)
    status, _ = client.request("DELETE", "/" + index)
    check(status in {200, 404})
    status, _ = client.request("GET", "/" + index)
    check(status == 404)
    work = Path(cfg["root"]) / slot
    if work.exists():
        shutil.rmtree(work)
