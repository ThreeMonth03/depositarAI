"""Match Helm to the API Service selector before upgrading the site."""

import json
import os
from collections.abc import Mapping, Sequence
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from depositarai.operations.deployment.refresh.record import API, SLOT
from depositarai.operations.deployment.release.commands import (
    CLIENT_SIDE,
    HELM_COMMAND_SECONDS,
    HELM_WAIT_SECONDS,
    WAIT,
    ReleaseCommands,
    ReleaseError,
    _deployments,
    _require,
    _status,
    template_version,
)
from depositarai.operations.deployment.release.preflight import (
    api_selector,
    release_workloads,
)

RENDER_SECONDS = 90
SYNC_SECONDS = 2 * RENDER_SECONDS + HELM_COMMAND_SECONDS + 80


class SlotSync(ReleaseCommands):
    """Record the catalog that answers searches in a Helm revision."""

    # The running release may precede a failed attempt to sync the selector.
    def incumbent(self, latest: Mapping[str, Any]):
        status = _status(latest)
        if status == "deployed":
            return latest
        # A failed upgrade or an interrupted rollback can also leave different
        # versions behind the Service. Only a verified slot sync clears this.
        self.halfway = True
        # Only an interrupted slot-sync may follow the running release.
        _require(
            self.slot and status in {"failed", "pending-upgrade"},
            "incumbent Helm status",
        )
        version = latest["version"] - 1
        previous = self.status("--revision", str(version))
        _require(
            previous["version"] == version and _status(previous) == "deployed",
            "incumbent Helm status",
        )
        self.resume = latest
        return previous

    def sync_slot(self, previous: Mapping[str, Any]):
        config = previous.get("config") or {}
        old = release_workloads(previous["manifest"], self.namespace)
        if _slot(previous) == self.slot:
            _require(not self.resume, "incumbent Helm status")
            _require(
                api_selector(old) == self.route_selector(),
                "incumbent Service selector",
            )
            return previous

        saved_chart = os.environ.get("K3S_INCUMBENT_CHART")
        if not saved_chart or not Path(saved_chart).exists():
            raise ReleaseError("incumbent chart required for slot-sync")
        chart = str(Path(saved_chart).resolve())
        target = deepcopy(config)
        # Remove after 2027-03-31: render the incumbent with its own keys.
        if "cutover" in target and "slot" not in target.get("refresh", {}):
            target["cutover"]["refreshSlot"] = self.slot
        else:
            target.setdefault("refresh", {})["slot"] = self.slot
        latest, state = self.resume or previous, "failed"
        with TemporaryDirectory() as directory:
            values = Path(directory) / "values.json"
            command = (
                "upgrade",
                self.name,
                chart,
                "--reset-values",
                "--no-hooks",
                CLIENT_SIDE,
                "-f",
                str(values),
            )
            before = self.render_sync(chart, values, config)
            after = self.render_sync(chart, values, target)
            _require(before == old, "slot-sync incumbent chart and values")
            _check_sync_diff(before, after, self.route_selector())
            if self.resume:
                rows = release_workloads(latest["manifest"], self.namespace)
                _require(
                    latest.get("config") == target and rows == after,
                    "slot-sync resume target",
                )
            self.check_route()
            _require(self.status() == latest, "slot-sync incumbent revision")
            self.budget(SYNC_SECONDS + RENDER_SECONDS + self.tail, "slot-sync")
            self.halfway = True
            try:
                if self.resume:
                    # Roll forward: re-apply the interrupted sync revision.
                    self.helm_rollback(latest["version"], HELM_WAIT_SECONDS)
                else:
                    self.helm(*command, *WAIT, timeout=HELM_COMMAND_SECONDS)
                synced = self.status()
                _require(
                    synced["version"] == latest["version"] + 1
                    and _status(synced) == "deployed"
                    and synced.get("config") == target
                    and release_workloads(synced["manifest"], self.namespace)
                    == after,
                    "slot-sync Helm read-back",
                )
                self.check_route()
                state = "resumed" if self.resume else "ok"
                self.halfway = self.mixed
            finally:
                print(f"release_slot_sync={state}", flush=True)
        print(f"release_slot_sync_revision={synced['version']}", flush=True)
        self.resume = None
        return synced

    def render_sync(self, chart: str, values: Path, config: Mapping[str, Any]):
        # Render offline: a pending revision blocks Helm's upgrade dry run.
        values.write_text(json.dumps(config), encoding="utf-8")
        output = self.helm(
            "template",
            self.name,
            chart,
            *template_version(),
            "--is-upgrade",
            "--no-hooks",
            "-f",
            str(values),
            timeout=RENDER_SECONDS,
        )
        return release_workloads(output.decode(), self.namespace)


def _slot(release: Mapping[str, Any]):
    return stored_slot(release.get("config") or {})


def stored_slot(config: Mapping[str, Any]):
    refresh = config.get("refresh") or {}
    # Remove after 2027-03-31: rollback restores the old chart and values.
    cutover = config.get("cutover") or {}
    if "refreshSlot" in cutover:
        slot = cutover["refreshSlot"]
        _require(
            refresh.get("slot", slot) == slot,
            "cutover.refreshSlot and refresh.slot disagree",
        )
        return slot
    return refresh.get("slot")


def _check_sync_diff(
    before: Sequence[Mapping[str, Any]],
    after: Sequence[Mapping[str, Any]],
    selector: Mapping[str, str],
):
    _require(api_selector(after) == selector, "slot-sync Service selector")
    # Compare every resource, including Secrets, with only the slot and seed
    # replicas masked. Helm hooks are disabled for this revision.
    before, after = deepcopy(before), deepcopy(after)
    for rows in (before, after):
        api_selector(rows).pop(SLOT, None)
        _deployments(rows)[API]["spec"].pop("replicas", None)
    _require(before == after, "slot-sync render diff")
