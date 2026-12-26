"""Return to the preceding catalog and remember the rejected one."""

import re
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from depositarai.catalog.index_name import GENERATION
from depositarai.operations.catalog import reuse
from depositarai.operations.metadata_sync.storage import (
    Baseline,
)

from . import preflight, recovery
from . import status as refresh_status
from .cluster import (
    Cluster,
    check,
    withdrawal_list,
)
from .preflight import verify_index
from .promotion import promote
from .record import (
    FIRST_SLOTS,
    SLOT,
    name,
    rejected,
)
from .recovery import (
    MAX_ROLLOUT_WAIT,
    ROLLOUT_TIMEOUT_MARGIN,
    set_api_replicas,
    undo_return,
)
from .timing import ROLLBACK_RESERVE, VERIFY_RESERVE


def previous_target(
    cluster: Cluster, cfg: Mapping[str, Any], state: dict[str, Any]
):
    previous = state["previous"]
    slot = previous["slot"]
    check(slot != state["active"]["slot"])
    check(slot in FIRST_SLOTS or re.fullmatch(GENERATION, slot))
    check(
        previous.get("generation") == (None if slot in FIRST_SLOTS else slot)
    )
    bundle = Baseline(Path(previous["bundle_path"]), previous["manifest"])
    check(bundle.catalog.bundle_id == previous["bundle_id"])
    client, _ = preflight.check_refresh_tls(cluster, cfg)
    verify_index(client, previous)
    reuse.verify_stored_inventory(
        client, bundle.catalog, preflight.catalog_index_name(previous)
    )
    row = cluster.get("deployment", name(slot))
    spec = row["spec"]
    check(spec["selector"]["matchLabels"][SLOT] == slot)
    check(spec["replicas"] in (0, 1))
    check_withdrawals(cluster, state["active"], spec)
    return row


def check_withdrawals(
    cluster: Cluster,
    active: Mapping[str, Any],
    target: Mapping[str, Any],
):
    """Require both deployments to mount the same withdrawal list."""
    row = cluster.get("deployment", name(active["slot"]))
    check(withdrawal_list(target) == withdrawal_list(row["spec"]))


def use_previous(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    save: Callable[[], None],
    progress: refresh_status.Progress,
):
    progress.stage = "verify_active"
    cluster.verify_route(state["active"], state["service_uid"])
    active, previous = state["active"], state.get("previous")
    if (
        "rejected" in state
        and not rejected(state, active["bundle_id"])
        and state.get("restored_slot", active["slot"]) == active["slot"]
        and previous
        and previous["bundle_id"] == state["rejected"]
    ):
        return {"status": "already_restored"}
    progress.stage = "verify_previous"
    if (
        not previous
        or state.get("previous_unserved")
        or rejected(state, previous["bundle_id"])
    ):
        return {"status": "failed", "reason": "no_previous_catalog"}
    # A release may have changed the API since the last refresh.
    if previous["revision"] != active["revision"]:
        return {"status": "failed", "reason": "previous_release"}
    row = previous_target(cluster, cfg, state)
    state.update(pending=previous, returning=row["spec"]["replicas"])
    try:
        save()
    except BaseException:
        # A directory fsync can fail after the pending file was replaced.
        del state["pending"], state["returning"]
        save()
        raise
    try:
        if not state["returning"]:
            cluster.deadline += MAX_ROLLOUT_WAIT + ROLLOUT_TIMEOUT_MARGIN
            set_api_replicas(cluster, previous["slot"], row, 1)
            recovery.wait_for_api(cluster, previous)
        else:
            cluster.probe(cluster.target(previous)[1], previous, retry=False)
        service = cluster.service(state["service_uid"])
    except BaseException:
        cluster.deadline = time.monotonic() + ROLLBACK_RESERVE
        undo_return(cluster, state, save, progress)
        raise
    deadline = time.monotonic() + VERIFY_RESERVE
    promote(cluster, cfg, state, save, service, deadline, progress)
    return {"status": "restored"}
