"""Plan the changes and roll out Helm and the routed API together."""

import json
import math
import re
import sys
import time
from base64 import b64decode
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from typing import Any

from depositarai.operations.deployment.refresh.record import (
    API,
    FIRST_SLOTS,
    SLOT,
    candidate_spec,
    served_catalog,
)
from depositarai.operations.deployment.release.capacity import (
    evaluate_capacity,
    replica_set_owners,
    scale_down_targets,
)
from depositarai.operations.deployment.release.commands import (
    COMMAND_TIMEOUT_GRACE,
    HELM_COMMAND_SECONDS,
    HELM_STATES,
    HELM_WAIT_SECONDS,
    RUN_SECONDS,
    ReleaseError,
    _api_container,
    _deployments,
    _require,
    _status,
    _template,
    kubectl_wait,
)
from depositarai.operations.deployment.release.preflight import (
    release_workloads,
)
from depositarai.operations.deployment.release.slot import (
    RENDER_SECONDS,
    SYNC_SECONDS,
    SlotSync,
    _slot,
)
from depositarai.operations.deployment.release.verify import (
    ENDPOINT_MARGIN,
    VERSION_SECONDS,
    RoutedVerification,
    VersionPlan,
    _check_version,
)
from depositarai.serialization import strict_json

Deployments = Mapping[str, Mapping[str, Any]]

# Reserve command overhead and time for Helm to settle.
ROUTED_ROLLOUT_MARGIN = 35
ROLLBACK_READBACK_SECONDS = 60 + VERSION_SECONDS
ROLLBACK_RESTORE_SECONDS = 30
# Helm's wait, kill grace and two reads, then the annotation and API reserves.
RESERVES = ROLLBACK_RESTORE_SECONDS + ROLLBACK_READBACK_SECONDS
ROLLBACK_SECONDS = HELM_WAIT_SECONDS + COMMAND_TIMEOUT_GRACE + 40 + RESERVES


def _remaining(deadline: float):
    seconds = math.floor(deadline - time.monotonic())
    _require(seconds > 0, "release time budget")
    return seconds


def _api_image(row: Mapping[str, Any]):
    return _api_container(row)["image"]


def _image_values(release: Mapping[str, Any]):
    return (release.get("config") or {}).get("images") or {}


def _op(op: str, path: str, value: object):
    return {"op": op, "path": path, "value": value}


def _patch(row: Mapping[str, Any], operations: Sequence[Mapping[str, Any]]):
    identity = _op("test", "/metadata/uid", row["metadata"]["uid"])
    return (
        "patch",
        "deployment",
        row["metadata"]["name"],
        "--type=json",
        "-p",
        json.dumps([identity, *operations]),
    )


def _spec_patch(row: Mapping[str, Any], spec: Mapping[str, Any]):
    return _patch(
        row,
        [_op("test", "/spec", row["spec"]), _op("replace", "/spec", spec)],
    )


def _check_spec(row: Mapping[str, Any], *states: Mapping[str, Any]):
    """Refuse a routed API that something else changed."""
    _require(
        any(
            row["metadata"]["uid"] == state["metadata"]["uid"]
            and row["spec"] == state["spec"]
            for state in states
        ),
        "routed Deployment identity or settings",
    )


def _grace(row: Mapping[str, Any]):
    return _template(row)["spec"].get("terminationGracePeriodSeconds", 30)


def _standbys(live: Deployments, active: str | None):
    """Name the running APIs of the other slots. The chart has the first copy.

    Without an active slot, the release doesn't hold the lock of the refresh.
    """
    return [
        name
        for name, row in live.items()
        if active
        and row["spec"]["selector"].get("matchLabels", {}).get(SLOT)
        not in (None, *FIRST_SLOTS, active)
        and row["spec"].get("replicas", 1)
    ]


class Rollout(SlotSync, RoutedVerification):
    def plan(self, rendered: Deployments):
        releases = strict_json(
            self.helm(
                "list",
                *HELM_STATES,
                "--filter",
                f"^{re.escape(self.name)}$",
                "-o",
                "json",
            )
        )
        previous = self.status() if releases else None
        _require(
            previous is not None or not self.slot, "refresh release history"
        )
        old = {}
        if previous is not None:
            previous = self.incumbent(previous)
            old = _deployments(
                release_workloads(previous["manifest"], self.namespace)
            )
        live = self.inventory()
        self.check_route()
        changed, scale_down_only = _changed_deployments(rendered, old, live)
        candidate = None
        if self.routed:
            baseline = live[self.routed]
            self.check_routed_deployment(baseline)
            # An earlier release can have ended between Helm and the API.
            # Its Pod then differs in the version or in a setting. A restart
            # by hand changes only an annotation.
            due = self.routed_candidate(baseline, old[API])
            pods = [_template(row)["spec"] for row in (due, baseline)]
            self.mixed = pods[0] != pods[1]
            self.halfway |= self.mixed
            self.check_key(baseline, rendered[API])
            candidate = self.routed_candidate(baseline, rendered[API])
            if candidate["spec"] != baseline["spec"]:
                changed[self.routed] = candidate["spec"]
        for name in _standbys(live, self.slot):
            changed[name] = {**live[name]["spec"], "replicas": 0}
            scale_down_only.add(name)
        scale_downs = scale_down_targets(changed, live)
        report = evaluate_capacity(
            strict_json(self.kube("get", "nodes", "-o", "json")),
            strict_json(
                self.kube("get", "pods", "--all-namespaces", "-o", "json")
            ),
            self.namespace,
            changed,
            live,
            replica_set_deployments=self.scale_down_owners(live, scale_downs),
            scale_down_only=scale_down_only,
        )
        self.listener_changed = _listener_changed(rendered, old, live)
        # Replacing the listener can briefly interrupt visitor access.
        report["office_origin_template_changed"] = self.listener_changed
        print(json.dumps(report), flush=True)
        _require(not report["reasons"], "scheduler capacity")
        return previous, live, candidate

    def check_key(self, *rows: Mapping[str, Any]):
        """Compare the key of the website with that of the serving API."""
        keys = set()
        for row in rows:
            volumes = _template(row)["spec"]["volumes"]
            [name] = [
                volume["secret"]["secretName"]
                for volume in volumes
                if volume["name"] == "query-credentials"
            ]
            path = "jsonpath={.data.api_key}"
            key = b64decode(self.kube("get", "secret", name, "-o", path))
            # A key may end with a newline, and `read_secret` drops it.
            keys.add(key.removesuffix(b"\n"))
        _require(len(keys) == 1, "another API key in inputs.queryCredentials")

    def routed_candidate(
        self, baseline: Mapping[str, Any], rendered: Mapping[str, Any]
    ):
        """Give the routed API the chart's settings and its own catalog.

        The cluster fills in its defaults without a change, so the read-backs
        can compare the whole result.
        """
        spec = candidate_spec(
            deepcopy(rendered["spec"]), *served_catalog(baseline["spec"])
        )
        return strict_json(
            self.kube(
                *_spec_patch(baseline, spec), "--dry-run=server", "-o", "json"
            )
        )

    def scale_down_owners(
        self, live: Deployments, scale_downs: Mapping[str, int]
    ):
        if not scale_downs:
            return {}
        deployments_by_uid = {
            live[name]["metadata"]["uid"]: name for name in scale_downs
        }
        replica_sets = self.items("replicasets", timeout=20)
        return replica_set_owners(replica_sets, deployments_by_uid)

    def plan_budget(
        self,
        previous: Mapping[str, Any] | None,
        live: Deployments,
        candidate: Mapping[str, Any] | None,
    ):
        verify = 0
        if candidate and self.routed:
            rows = live[self.routed], candidate
            grace = max(map(_grace, rows))
            verify = 20 + grace + ENDPOINT_MARGIN + VERSION_SECONDS
        upgrade = HELM_COMMAND_SECONDS + ROLLBACK_SECONDS if previous else 660
        stop = 20 * len(_standbys(live, self.slot))
        self.tail = stop + upgrade + verify
        sync = (
            self.slot
            and previous is not None
            and (self.resume or _slot(previous) != self.slot)
        )
        worst = RUN_SECONDS - (self.deadline - time.monotonic())
        worst += RENDER_SECONDS + self.tail + (SYNC_SECONDS if sync else 0)
        print(f"release_worst_case_seconds={math.ceil(worst)}", flush=True)

    def stop_standbys(self, live: Deployments):
        """Stop the API of the day before, because a new one may need room."""
        for name in _standbys(live, self.slot):
            stop = _op("replace", "/spec/replicas", 0)
            self.kube(*_patch(live[name], [stop]))
            print(f"release_standby_stopped={name}", flush=True)

    def wait_started(
        self, job: Future[bytes], revision: int, images: Mapping[str, str]
    ):
        deadline = time.monotonic() + 50
        while True:
            finished = job.done()
            if finished:
                job.result()
            current = self.status()
            if current["version"] == revision:
                _require(
                    _status(current) in {"pending-upgrade", "deployed"},
                    "target Helm status",
                )
                _require(
                    _image_values(current) == images, "target Helm images"
                )
                return
            _require(
                current["version"] == revision - 1
                and not finished
                and time.monotonic() < deadline,
                "target Helm revision",
            )
            time.sleep(1)

    def rollout(self, name: str | None, watch_deadline: float):
        wait, timeout = kubectl_wait(
            _remaining(watch_deadline) + COMMAND_TIMEOUT_GRACE,
            COMMAND_TIMEOUT_GRACE,
        )
        self.kube(
            "rollout", "status", f"deployment/{name}", wait, timeout=timeout
        )

    def forward(
        self,
        command: Sequence[str],
        revision: int,
        api_patch: tuple[str, ...] | None,
        images: Mapping[str, str],
        *,
        timeout: int,
    ):
        deadline = time.monotonic() + HELM_WAIT_SECONDS - ROUTED_ROLLOUT_MARGIN
        with ThreadPoolExecutor(max_workers=1) as executor:
            job = executor.submit(self.helm, *command, timeout=timeout)
            try:
                if api_patch:
                    self.wait_started(job, revision, images)
                    self.check_route()
                    self.kube(
                        *api_patch, timeout=min(20, _remaining(deadline))
                    )
                    self.rollout(self.routed, deadline)
            except Exception:
                if (error := job.exception()) is not None:
                    self.failure = "Helm and the API rollout failed"
                    detail = (
                        str(error)
                        if isinstance(error, ReleaseError)
                        else type(error).__name__
                    )
                    print(f"release_helm=failed ({detail})", file=sys.stderr)
                else:
                    self.failure = "Helm finished, but the API rollout failed"
                    print("release_helm=completed", file=sys.stderr)
                raise
            job.result()
        self.failure = "Helm finished, but release verification failed"
        current = self.status()
        _require(current["version"] == revision, "target Helm revision")
        _require(_status(current) == "deployed", "target Helm status")
        _require(_image_values(current) == images, "target Helm images")
        self.check_route()

    def verify_routed(
        self,
        baseline: Mapping[str, Any],
        candidate: Mapping[str, Any],
        version_plan: VersionPlan,
    ):
        row = self.inventory()[self.routed]
        self.check_routed_deployment(row)
        _check_spec(row, candidate)
        grace = max(_grace(baseline), _grace(row))
        peer = self.wait_endpoint(
            row, time.monotonic() + grace + ENDPOINT_MARGIN
        )
        stale = (version_plan.incumbent or {}).get("revision")
        _check_version(
            peer,
            version_plan.key,
            version_plan.expected,
            stale,
            deadline=time.monotonic() + VERSION_SECONDS,
        )


def _listener_changed(
    rendered: Deployments, old: Deployments, live: Deployments
):
    name = "office-origin"
    if name not in rendered:
        return name in old or name in live
    return (
        name not in old
        or name not in live
        or _template(rendered[name]) != _template(old[name])
    )


def _changed_deployments(
    rendered: Deployments, old: Deployments, live: Deployments
):
    changed = {}
    scale_down_only = set()
    for name, row in rendered.items():
        spec = row["spec"]
        if name not in old or name not in live:
            changed[name] = spec
            continue
        replicas = spec.get("replicas", 1)
        incumbents = live[name]["spec"].get("replicas", 1)
        if _template(row) != _template(old[name]):
            strategy = spec.get("strategy")
            if strategy == old[name]["spec"].get("strategy"):
                strategy = live[name]["spec"].get("strategy")
            changed[name] = {**spec, "strategy": strategy}
        elif replicas > incumbents:
            # A replica-only increase creates no replacement Pods.
            changed[name] = {**spec, "strategy": {"type": "Recreate"}}
        elif replicas < incumbents:
            changed[name] = spec
            scale_down_only.add(name)
    return changed, scale_down_only
