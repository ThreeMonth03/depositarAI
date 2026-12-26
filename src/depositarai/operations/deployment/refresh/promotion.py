"""Verify the candidate on the live route before committing the switch."""

from collections.abc import Callable, Mapping
from typing import Any

from . import recovery
from . import status as refresh_status
from .cluster import (
    Cluster,
)
from .preflight import catalog_index_name
from .timing import ROLLBACK_RESERVE


def promote(
    cluster: Cluster,
    cfg: Mapping[str, Any],
    state: dict[str, Any],
    save: Callable[[], None],
    service: Mapping[str, Any],
    deadline: float,
    progress: refresh_status.Progress,
):
    active, candidate = state["active"], state["pending"]
    cluster.deadline = deadline - ROLLBACK_RESERVE
    before = state.copy()
    try:
        progress.stage = "switch_route"
        cluster.switch(service, active["slot"], candidate["slot"])
        progress.stage = "verify_route"
        cluster.verify_route(candidate, state["service_uid"])
        progress.stage = "commit"
        state.update(active=state.pop("pending"), previous=active)
        if "returning" in state:
            del state["returning"]
            state["rejected"] = active["bundle_id"]
        else:
            state.pop("rejected", None)
        try:
            save()
        except OSError:
            save()
    except BaseException:
        # A directory sync can fail after a rename. For a regular refresh,
        # keep the verified route. For a return, restore the original
        # route and journal together, including the standby's replica count.
        if progress.stage == "commit":
            if "returning" not in before:
                raise
            state.clear()
            state.update(before)
        failed_stage, progress.stage = progress.stage, "recover"
        cluster.deadline = deadline
        recovery.recover(
            cluster, state, save, catalog_index_name(cfg["seed"]), progress
        )
        progress.stage = failed_stage
        raise
