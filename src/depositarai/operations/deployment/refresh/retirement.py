"""Remove the previous standby before staging a new candidate."""

import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from depositarai.operations.catalog import (
    access,
)

from . import status as refresh_status
from .cluster import (
    Cluster,
    check,
)
from .preflight import admin, catalog_index_name
from .record import (
    name,
)
from .recovery import ROLLOUT_TIMEOUT_MARGIN, idle_api, retired_slot


def retire(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    root: Path,
    progress: refresh_status.Progress,
):
    if (slot := retired_slot(cfg, state)) is None:
        return
    previous, active = state["previous"], state["active"]
    index = catalog_index_name(previous)
    check(slot != active["slot"] and index != catalog_index_name(active))
    cluster.verify_route(active, state["service_uid"])
    prior = progress.idle_api
    if previous.get("idle_retry"):
        # Keep cleanup marked failed until foreground deletion verifies drain.
        progress.idle_api = "failed"
        idle_api(cluster, state, slot, progress, wait=False)
    old = name(slot)
    cluster.call(
        "delete",
        "deployment",
        old,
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
        cluster.call("delete", kind, old, "--ignore-not-found", "--wait=false")
    client = admin(
        cluster, cfg, cluster.peer("opensearch-search"), retired_index=index
    )
    access.remove_user(client, index)
    status, _ = client.request("DELETE", "/" + index)
    check(status in {200, 404})
    work = root / slot
    if work.exists():
        shutil.rmtree(work)
