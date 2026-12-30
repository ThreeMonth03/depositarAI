"""Fence a failed switch and protect the serving API and its standby."""

import json
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from typing import Any

from . import status as refresh_status
from .cluster import (
    Cluster,
    check,
    check_withdrawals,
    guarded_patch,
    remaining,
)
from .preflight import catalog_index_name
from .record import (
    FIRST_SLOTS,
    SLOT,
    api_name,
)

# The conversation API startup probe allows 60 failures at 10 s intervals.
MAX_ROLLOUT_WAIT = 600
ROLLOUT_TIMEOUT_MARGIN = 5
# Whoever starts an idle API extends the deadline by the same time.
API_ROLLOUT_SECONDS = MAX_ROLLOUT_WAIT + ROLLOUT_TIMEOUT_MARGIN


def recover(
    cluster: Cluster,
    state: dict[str, Any],
    save: Callable[[], None],
    first_catalog_index: str,
    progress: refresh_status.Progress,
):
    pending, active = state["pending"], state["active"]
    uid = state["service_uid"]
    for attempt in range(3):
        try:
            service = cluster.service(uid, timeout=5)
            slot = service["spec"]["selector"][SLOT]
            check(slot in {pending["slot"], active["slot"]})
            if slot != active["slot"]:
                serving_api = cluster.get(
                    "deployment", api_name(active["slot"])
                )
                candidate = cluster.get(
                    "deployment", api_name(pending["slot"])
                )
                check_withdrawals(serving_api["spec"], candidate["spec"])
            # Even a no-op selector change fences a queued forward patch.
            switch = cluster.switch(service, slot, active["slot"], timeout=5)
            state["catalog_switch"] = {"slot": active["slot"], "id": switch}
        except (OSError, subprocess.SubprocessError):
            if attempt == 2:
                raise
        else:
            break
    if "returning" in state:
        undo_return(cluster, state, save, progress)
    else:
        retain_candidate(cluster, state, save, first_catalog_index, progress)


def undo_return(
    cluster: Cluster,
    state: dict[str, Any],
    save: Callable[[], None],
    progress: refresh_status.Progress,
):
    """Keep the previous catalog, including its original standby state."""
    cluster.verify_route(state["active"], state["service_uid"])
    if state["returning"] == 0:
        check(idle_api(cluster, state, state["pending"]["slot"], progress))
    del state["returning"], state["pending"]
    save()


def scale_down_candidate(cluster: Cluster, slot: str, *, fence: bool = False):
    deployment = api_name(slot)
    row = cluster.call(
        "get",
        "deployment",
        deployment,
        "--ignore-not-found",
        "-o",
        "json",
        timeout=5,
    )
    if row is None or (row["spec"]["replicas"] == 0 and not fence):
        return
    set_api_replicas(cluster, slot, row, 0)


def set_api_replicas(
    cluster: Cluster, slot: str, row: Mapping[str, Any], replicas: int
):
    changes = [
        {
            "op": "test",
            "path": f"/spec/selector/matchLabels/{SLOT}",
            "value": slot,
        },
        {"op": "replace", "path": "/spec/replicas", "value": replicas},
    ]
    patch = guarded_patch(
        row["metadata"], changes, fence=replicas == row["spec"]["replicas"]
    )
    cluster.call(
        "patch",
        "deployment",
        api_name(slot),
        "--type=json",
        "-p",
        json.dumps(patch),
        timeout=5,
    )


def warm_rollback_target(cluster: Cluster, state: dict[str, Any]):
    active = state["active"]
    slot = active["slot"]
    pending = state["pending"]
    service = cluster.service(state["service_uid"], timeout=5)
    routed = service["spec"]["selector"][SLOT]
    check(routed in {slot, pending["slot"]})
    deployment = cluster.get("deployment", api_name(slot), timeout=5)
    replicas = deployment["spec"]["replicas"]
    if replicas and routed == slot:
        return
    # Manual recovery can wait for a cold start before it fences the route.
    cluster.deadline += API_ROLLOUT_SECONDS
    if not replicas:
        set_api_replicas(cluster, slot, deployment, 1)
    wait_for_api(cluster, active)


def idle_api(
    cluster: Cluster,
    state: dict[str, Any],
    slot: str,
    progress: refresh_status.Progress,
    *,
    wait: bool = True,
):
    # A queued forward patch must be fenced before idling its target.
    try:
        active = state["active"]["slot"]
        service = cluster.service(state["service_uid"], timeout=5)
        check(slot != active and service["spec"]["selector"][SLOT] == active)
        if "returning" in state:
            scale_down_candidate(cluster, slot, fence=True)
        else:
            scale_down_candidate(cluster, slot)
        if wait:
            wait_for_pod_drain(cluster, slot)
    except (
        KeyError,
        OSError,
        TypeError,
        ValueError,
        subprocess.SubprocessError,
    ) as error:
        detail = type(error).__name__
        print(f"k3s_refresh_idle_api_failed {detail}", file=sys.stderr)
        progress.idle_api = "failed"
        progress.candidate_scale_down_error = detail
        return False
    if progress.idle_api == "skipped":
        progress.idle_api = "ok"
    return True


def wait_for_pod_drain(cluster: Cluster, slot: str):
    # Terminating Pods retain requests until they exit.
    while any(
        pod.get("status", {}).get("phase") in {"Pending", "Running", "Unknown"}
        for pod in cluster.pods(slot)
    ):
        time.sleep(remaining(cluster.deadline, 0.5))


def retain_candidate(
    cluster: Cluster,
    state: dict[str, Any],
    save: Callable[[], None],
    first_catalog_index: str,
    progress: refresh_status.Progress,
    *,
    route_unchanged: bool = False,
):
    pending, active = state["pending"], state["active"]
    slot = pending["slot"]
    retirable = catalog_index_name(pending) not in {
        first_catalog_index,
        catalog_index_name(active),
    }
    if retirable:
        check(slot not in FIRST_SLOTS and slot != active["slot"])
    try:
        cluster.verify_route(active, state["service_uid"])
    except BaseException:
        if route_unchanged and retirable:
            idle_api(cluster, state, slot, progress)
        raise
    if retirable:
        state["previous"] = {**pending, "idle_retry": True}
        # This slot is kept for retirement. It never passed promotion.
        state["previous_unserved"] = True
    del state["pending"]
    # Save before scaling so interruption still leaves a retirement record.
    save()
    if retirable and idle_api(cluster, state, slot, progress):
        state["previous"] = pending
        save()


def retired_slot(cfg: Mapping[str, Any], state: dict[str, Any]):
    """Name the copy to replace, excluding the first one."""
    previous = state.get("previous")
    if (
        not previous
        or previous["slot"] in FIRST_SLOTS
        or catalog_index_name(previous) == catalog_index_name(cfg["seed"])
    ):
        return None
    return previous["slot"]


def wait_for_api(cluster: Cluster, release: Mapping[str, Any]):
    cluster.call(
        "rollout",
        "status",
        "deployment/" + api_name(release["slot"]),
        timeout=API_ROLLOUT_SECONDS,
        kubectl_timeout_margin=ROLLOUT_TIMEOUT_MARGIN,
    )
    cluster.probe(cluster.target(release)[1], release)
