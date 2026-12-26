"""Run the Helm release and the routed API image change as one transaction."""

import json
import math
import os
import re
import sys
import time
from base64 import b64decode
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.catalog.policy import bundle_recipe_version
from depositarai.operations.deployment.opensearch_tls import read_bounded
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh.record import (
    API,
    FIRST_SLOTS,
    MAX_BYTES,
    SLOT,
    STATE,
    as_owner,
    candidate_spec,
    initial_catalog,
    read_record,
    served_catalog,
)
from depositarai.operations.deployment.release import units as release_units
from depositarai.operations.deployment.release.capacity import (
    evaluate_capacity,
    replica_set_owners,
    scale_down_targets,
)
from depositarai.operations.deployment.release.commands import (
    COMMAND_TIMEOUT_GRACE,
    HELM_COMMAND_SECONDS,
    HELM_WAIT_SECONDS,
    RUN_SECONDS,
    WAIT,
    ReleaseError,
    _api_container,
    _deployments,
    _require,
    _status,
    _template,
    kubectl_wait,
)
from depositarai.operations.deployment.release.preflight import (
    read_release_workloads,
    release_workloads,
)
from depositarai.operations.deployment.release.slot import (
    RENDER_SECONDS,
    SYNC_SECONDS,
    SlotSync,
    _api_selector,
    _slot,
)
from depositarai.operations.deployment.release.verify import (
    ENDPOINT_MARGIN,
    VERSION_SECONDS,
    RoutedVerification,
    VersionPlan,
    _check_version,
)
from depositarai.operations.metadata_sync import storage
from depositarai.operations.shared import source_identity
from depositarai.serialization import strict_json

from .visitor_data import record

Deployments = Mapping[str, Mapping[str, Any]]

CHART = "deploy/k3s/chart"
# Reserve command overhead and time for Helm to settle.
ROUTED_ROLLOUT_MARGIN = 35
ROLLBACK_READBACK_SECONDS = 60 + VERSION_SECONDS
ROLLBACK_RESTORE_SECONDS = 30
# Helm's wait, kill grace and two reads, then the annotation and API reserves.
RESERVES = ROLLBACK_RESTORE_SECONDS + ROLLBACK_READBACK_SECONDS
ROLLBACK_SECONDS = HELM_WAIT_SECONDS + COMMAND_TIMEOUT_GRACE + 40 + RESERVES
TRANSACTION_FLAGS = {
    "--atomic",
    "--rollback-on-failure",
    "--timeout",
    "--reset-values",
    "--reuse-values",
    "--reset-then-reuse-values",
    "--cleanup-on-fail",
    "--history-max",
}


def _remaining(deadline: float):
    seconds = math.floor(deadline - time.monotonic())
    _require(seconds > 0, "release time budget")
    return seconds


def _check_options(options: Sequence[str]):
    for option in options:
        flag = option.partition("=")[0]
        _require(
            flag not in TRANSACTION_FLAGS
            and not flag.startswith(("--wait", "--force")),
            "Helm transaction option is managed by the release command",
        )


def _annotations(row: Mapping[str, Any]):
    return _template(row)["metadata"].get("annotations") or {}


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


def _version(row: Mapping[str, Any]):
    env = {
        item["name"]: item.get("value") for item in _api_container(row)["env"]
    }
    return _api_image(row), env.get("SOURCE_REVISION")


class UpgradeError(ReleaseError):
    """Keep the original diagnostic and the outcome of recovery together."""

    def __init__(self, error: Exception, summary: str):
        super().__init__(
            str(error)
            if isinstance(error, ReleaseError)
            else "invalid release read-back"
        )
        self.summary = summary


class Release(SlotSync, RoutedVerification):
    mixed = False

    def plan(self, rendered: Deployments):
        releases = strict_json(
            self.helm(
                "list",
                "--all",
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
            self.check_key(baseline, rendered[API])
            # An earlier release can have ended between Helm and the API.
            self.mixed = _version(old[API]) != _version(baseline)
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
        self.office_gap = _office_origin_change(rendered, old, live)
        report["office_origin_template_changed"] = self.office_gap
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
        replica_sets = strict_json(
            self.kube("get", "replicasets", "-o", "json")
        )
        return replica_set_owners(replica_sets["items"], deployments_by_uid)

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

    def rollback_plan(
        self,
        previous: Mapping[str, Any],
        live: Deployments,
        candidate: Mapping[str, Any] | None,
    ):
        revision = previous["version"]
        current = self.status()
        _require(current["version"] == revision + 1, "rollback Helm revision")
        _require(
            _status(current) in {"deployed", "failed", "pending-upgrade"},
            "rollback Helm status",
        )
        saved = self.status("--revision", str(revision))
        _require(
            saved["version"] == revision
            and _status(saved) in {"deployed", "superseded"}
            and saved.get("config") == previous.get("config")
            and saved["manifest"] == previous["manifest"],
            "rollback Helm history",
        )
        self.check_route()
        now = self.inventory()
        patch = None
        if self.routed and candidate is not None:
            row, before = now[self.routed], live[self.routed]
            self.check_routed_deployment(row)
            _check_spec(row, before, candidate)
            if row["spec"] != before["spec"]:
                patch = _spec_patch(row, before["spec"])
        old = _deployments(
            release_workloads(saved["manifest"], self.namespace)
        )
        return patch, _saved_annotations(old, live, now)

    def restore_annotations(
        self,
        saved: Mapping[str, tuple[str | None, Mapping[str, str]]],
        failures: list[str],
        deadline: float,
    ):
        if not saved:
            return []
        current = self.inventory(timeout=min(20, _remaining(deadline)))
        changed = []
        for name, (uid, desired) in saved.items():
            try:
                row = current[name]
                _require(
                    uid in (None, row["metadata"]["uid"]),
                    "rollback Deployment identity",
                )
                if _annotations(row) != desired:
                    self.kube(
                        *_annotation_patch(row, desired),
                        timeout=min(20, _remaining(deadline)),
                    )
                    changed.append(name)
            except (KeyError, TypeError, ValueError):
                failures.append(f"Deployment {name} annotations restore")
        observed = self.inventory(timeout=min(20, _remaining(deadline)))
        _require(
            all(
                uid in (None, observed[name]["metadata"]["uid"])
                and _annotations(observed[name]) == desired
                for name, (uid, desired) in saved.items()
            ),
            "Deployment annotations read-back",
        )
        return changed

    def verify_routed_rollback(
        self, before: Mapping[str, Any], deadline: float
    ):
        readback = deadline - VERSION_SECONDS
        self.rollout(self.routed, readback - COMMAND_TIMEOUT_GRACE)
        row = self.inventory(timeout=min(20, _remaining(readback)))[
            self.routed
        ]
        self.check_routed_deployment(row)
        _check_spec(row, before)
        wanted = row["spec"].get("replicas", 1)
        _require(
            0 < wanted <= row["status"].get("readyReplicas", 0),
            "routed API rollback read-back",
        )
        peer = self.wait_endpoint(row, readback)
        plan = self.version_plan
        try:
            _check_version(
                peer,
                plan.key,
                plan.incumbent,
                plan.expected["revision"],
                deadline=min(deadline, time.monotonic() + VERSION_SECONDS),
                prefix="rollback_",
            )
        except ReleaseError as error:
            raise ReleaseError(
                f"rollback version check failed ({error})"
            ) from error

    def restore_helm(self, previous: Mapping[str, Any], deadline: float):
        # The caller reserves annotation time after this deadline, so a Helm
        # overrun ends these reads instead of spending that reserve.
        seconds = min(
            HELM_WAIT_SECONDS,
            _remaining(deadline - COMMAND_TIMEOUT_GRACE - 40),
        )
        self.helm_rollback(previous["version"], seconds)
        restored = self.status(timeout=min(20, _remaining(deadline)))
        _require(
            restored["version"] == previous["version"] + 2
            and _status(restored) == "deployed"
            and restored.get("config") == previous.get("config")
            and restored["manifest"] == previous["manifest"],
            "Helm rollback read-back",
        )
        self.check_route(timeout=min(20, _remaining(deadline)))

    def wait_annotation_rollouts(
        self, changed: Sequence[str], deadline: float, failures: list[str]
    ):
        for name in changed:
            try:
                self.rollout(name, deadline - COMMAND_TIMEOUT_GRACE)
            except ReleaseError:
                failures.append(f"Deployment {name} annotations rollout")

    def rollback(
        self,
        previous: Mapping[str, Any],
        live: Deployments,
        candidate: Mapping[str, Any] | None,
    ):
        try:
            patch, saved = self.rollback_plan(previous, live, candidate)
        except (KeyError, TypeError, ValueError) as error:
            detail = (
                str(error)
                if isinstance(error, ReleaseError)
                else "rollback read-back"
            )
            print(f"release_rollback=refused ({detail})", file=sys.stderr)
            return "was refused"
        deadline = time.monotonic() + ROLLBACK_SECONDS
        restore_deadline = (
            deadline - ROLLBACK_READBACK_SECONDS if self.routed else deadline
        )
        failures = []
        if self.mixed:
            failures.append(
                "Helm and the search API had different versions before this "
                "release"
            )
        if patch:
            try:
                self.kube(
                    *patch, timeout=min(20, _remaining(restore_deadline))
                )
            except ReleaseError:
                failures.append("routed API template restore")
        try:
            self.restore_helm(
                previous, restore_deadline - ROLLBACK_RESTORE_SECONDS
            )
        except (KeyError, TypeError, ValueError):
            failures.append("Helm rollback")
        # Helm's three-way rollback can remove the whole annotations map.
        changed = []
        try:
            changed = self.restore_annotations(
                saved, failures, restore_deadline
            )
        except (KeyError, TypeError, ValueError):
            failures.append("Deployment annotations read-back")
        if self.routed:
            self.check_restored_api(live[self.routed], deadline, failures)
        self.wait_annotation_rollouts(changed, deadline, failures)
        result = "failed (" + ", ".join(failures) + ")" if failures else "ok"
        print(f"release_rollback={result}", file=sys.stderr)
        return "failed" if failures else "succeeded"

    def check_restored_api(
        self, before: Mapping[str, Any], deadline: float, failures: list[str]
    ):
        try:
            self.verify_routed_rollback(before, deadline)
        except ReleaseError as error:
            failures.append(str(error))
        except (KeyError, TypeError, ValueError):
            failures.append("routed API rollout or read-back")

    def preview(
        self, command: Sequence[str], workloads: Sequence[Mapping[str, Any]]
    ):
        preview = strict_json(
            self.helm(
                *command,
                "--dry-run=server",
                "--hide-secret",
                "-o",
                "json",
                timeout=90,
            )
        )
        _require(
            release_workloads(preview["manifest"], self.namespace)
            == [row for row in workloads if row["kind"] != "Secret"],
            "Helm preview manifest",
        )
        if self.slot:
            _require(
                _api_selector(workloads) == self.route_selector(),
                "planned Service selector",
            )
            _require(
                preview.get("config", {}).get("refresh", {}).get("slot")
                == self.slot,
                "planned Helm slot",
            )
        return _image_values(preview)

    def apply(
        self, workloads: Sequence[Mapping[str, Any]], options: Sequence[str]
    ):
        _check_options(options)
        for row in workloads:
            if row["kind"] == "Service" and row["metadata"]["name"] == API:
                self.check_slot(row["spec"]["selector"])
        rendered = _deployments(workloads)
        options = (*options, *self.pin_input_checksums(rendered))
        previous, live, candidate = self.plan(rendered)
        if candidate and self.routed:
            self.version_plan = self.read_versions(live[self.routed])
        self.plan_budget(previous, live, candidate)
        if self.resume and previous is not None:
            previous = self.sync_slot(previous)
        values_policy = ("--reset-values",) if previous else ()
        command = (
            "upgrade",
            "--install",
            self.name,
            CHART,
            *options,
            *values_policy,
        )
        images = self.preview(command, workloads)
        _require(
            not candidate or images.get(API) == _api_image(candidate),
            "planned API image",
        )
        return self.upgrade(command, previous, live, candidate, images)

    def upgrade(
        self,
        command: Sequence[str],
        previous: Mapping[str, Any] | None,
        live: Deployments,
        candidate: Mapping[str, Any] | None,
        images: Mapping[str, str],
    ):
        baseline = live[self.routed] if self.routed else {}
        api_patch = None
        if candidate and candidate["spec"] != baseline["spec"]:
            api_patch = _spec_patch(baseline, candidate["spec"])
        if self.slot and previous is not None:
            previous = self.sync_slot(previous)
        revision = previous["version"] + 1 if previous else 1
        self.budget(self.tail, "Helm upgrade")
        self.stop_standbys(live)
        self.failure = "Helm failed"
        try:
            self.forward(
                (*command, *WAIT, *(() if previous else ("--atomic",))),
                revision,
                api_patch,
                images,
                timeout=HELM_COMMAND_SECONDS if previous else 660,
            )
            if candidate:
                self.failure = (
                    "Helm finished, but the new API failed verification"
                )
                self.verify_routed(baseline, candidate, self.version_plan)
        except (ValueError, KeyError, TypeError) as error:
            outcome = (
                self.rollback(previous, live, candidate)
                if previous
                else "was not verified"
            )
            raise UpgradeError(
                error, f"{self.failure} and rollback {outcome}."
            ) from error
        record(self.namespace)
        return revision


def _office_origin_change(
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


def _saved_annotations(old: Deployments, live: Deployments, now: Deployments):
    saved = {}
    for name in old:
        if name not in live:
            continue
        before = live[name]
        desired = _annotations(before)
        current = now.get(name)
        if current is not None:
            _require(
                current["metadata"]["uid"] == before["metadata"]["uid"],
                f"rollback Deployment identity {name}",
            )
        saved[name] = (before["metadata"]["uid"] if current else None, desired)
    return saved


def _annotation_patch(row: Mapping[str, Any], desired: Mapping[str, str]):
    return _patch(
        row,
        [
            _op(
                "test",
                "/metadata/resourceVersion",
                row["metadata"]["resourceVersion"],
            ),
            _op("add", "/spec/template/metadata/annotations", desired),
        ],
    )


def _active_record(record: Mapping[str, Any]):
    slot = record["active"]["slot"]
    _require(
        "pending" not in record
        and (slot in FIRST_SLOTS or re.fullmatch(r"[0-9a-f]{16}", slot)),
        "refresh journal active slot",
    )
    return record["active"]


def _refresh_active(
    root: Path | str, *, seed: Mapping[str, Any] | None = None
):
    fd = private_io.open_directory(Path(root))
    try:
        record = read_record(fd)
    except FileNotFoundError:
        if seed is None:
            raise
        record = {"active": initial_catalog(seed)}
    finally:
        os.close(fd)
    return _active_record(record)


def _warn_before_refresh(active: Mapping[str, Any]):
    """Read only the serving manifest, even when the seed is older."""
    if "bundle_path" not in active:
        return
    manifest = storage.bundle_manifest(
        active["bundle_path"],
        active["manifest"],
        ReleaseError("active catalog manifest changed"),
    )
    recipe = bundle_recipe_version(manifest["builder"]["source_sha256"])
    if recipe != RECIPE_VERSION:
        if active.get("slot") in FIRST_SLOTS:
            warning = (
                "The first catalog stays. After the second changed night, "
                "--use-previous can no longer reach it."
            )
        else:
            warning = (
                "After the switch, the refresh needs your approval to "
                "delete the previous catalog with the older recipe."
            )
        print(
            "The catalog recipe changed. The first refresh reads all "
            f"metadata and may need new vectors. {warning} See "
            "docs/guide/operations/update-the-site.md#after-the-first-refresh",
            flush=True,
        )


def _binding_target(active: Mapping[str, Any]):
    incumbent = os.environ.get("K3S_INCUMBENT_REVISION", "")
    target = source_identity.require_clean_revision(Path.cwd())
    _require(
        target == os.environ.get("K3S_RELEASE_REVISION"),
        "release checkout revision",
    )
    _require(
        re.fullmatch(r"[0-9a-f]{40}", incumbent),
        "missing incumbent refresh revision",
    )
    # If only the journal write failed, Helm already names the target.
    _require(
        incumbent == target or active.get("revision") in (incumbent, target),
        "incumbent refresh binding revision",
    )
    return target


def _move_refresh_binding(
    root: Path, fd: int, active: Mapping[str, Any], target: str
):
    # Helm and the routed API are already verified. On any error keep the
    # timer paused so a retry can finish publishing the binding. The account
    # owns the record, so a damaged one must not hide that the site changed.
    try:
        with as_owner(root):
            private_io.verify_directory(fd, root)
            record = read_record(fd)
            current = _active_record(record)
            _require(
                current == active,
                "refresh binding changed during Helm upgrade",
            )
            if current["revision"] != target:
                current["revision"] = target
                private_io.write_json(
                    fd, STATE, record, replace=True, max_bytes=MAX_BYTES
                )
    except (
        OSError,
        ValueError,
        AttributeError,
        LookupError,
        TypeError,
        RuntimeError,
    ) as error:
        raise ReleaseError(
            "Helm upgraded but refresh binding update failed"
        ) from error


def _apply_release(
    name: str,
    namespace: str,
    refresh_root: str,
    path: str,
    options: Sequence[str],
):
    workloads = read_release_workloads(Path(path), namespace)
    fields = {}
    if refresh_root:
        # The release script holds the refresh root flock through completion.
        root = Path(refresh_root)
        with as_owner(root):
            fd = private_io.open_directory(root)
        try:
            with as_owner(root):
                active = _active_record(read_record(fd))
                _warn_before_refresh(active)
                # The website can't start without the folder that it mounts.
                download = refresh_export.offered(root).parent
                download.mkdir(mode=0o700, exist_ok=True)
            target = _binding_target(active)
            transaction = Release(
                name, namespace, active["slot"], active["manifest"], root
            )
            revision = transaction.apply(workloads, options)
            _move_refresh_binding(root, fd, active, target)
        finally:
            os.close(fd)
        fields["refresh_source_revision"] = target
    else:
        transaction = Release(name, namespace, "")
        revision = transaction.apply(workloads, options)
    print(f"release_revision={revision}")
    _print_receipt(
        revision=revision,
        office_origin_template_changed=transaction.office_gap,
        **fields,
    )


def _print_receipt(**fields: str | int | bool):
    print(json.dumps({"release_receipt": fields}))


def _refresh_settings(config: Path, *, bounded: bool):
    try:
        raw = (
            read_bounded(config, MAX_BYTES) if bounded else config.read_bytes()
        )
    except FileNotFoundError:
        raise ReleaseError(
            "the refresh settings file is missing. Check REFRESH_CONFIG "
            "and the path in the installed refresh service"
        ) from None
    return strict_json(raw)


def _check_refresh_units(refresh_root: str):
    """Refuse a running refresh, and name the units that will change."""
    with as_owner(refresh_root):
        python, config = release_units.installed_refresh()
        release_units.require_absolute_paths(
            _refresh_settings(config, bounded=True)
        )
        release_units.require_stopped_refresh()
        drift = release_units.unit_drift(
            release_units.user_unit_directory(),
            release_units.render_units(Path.cwd(), python, config),
        )
    print(json.dumps({"refresh_unit_drift": drift}))


def _release_refresh_units(*paths: str | Path):
    checkout = Path.cwd()
    if len(paths) < 2:
        paths = (*release_units.installed_refresh(), *paths)
    python, config, *comparison = map(Path, paths)
    rendered = release_units.render_units(checkout, python, config)
    _require(python.is_file() and os.access(python, os.X_OK), "refresh Python")
    binding = _refresh_settings(config, bounded=False)
    release_units.require_absolute_paths(binding)
    directory = release_units.user_unit_directory()
    revision = source_identity.require_clean_revision(checkout)
    active = _refresh_active(binding["root"], seed=binding["seed"])
    _require(active["revision"] == revision, "refresh binding revision")
    release_units.confirm_and_record_embedding_digest(binding, *comparison)
    status, next_elapse = release_units.install_units(directory, rendered)
    print(f"refresh_units={status}")
    _print_receipt(
        refresh_source_revision=revision,
        refresh_units=status,
        refresh_next_elapse=next_elapse,
    )


def main():
    try:
        args = sys.argv[1:]
        mode = args[0] if args else ""
        if mode == "--check-refresh-units":
            _check_refresh_units(*args[1:])
        elif mode == "--refresh-units":
            _release_refresh_units(*args[1:])
        else:
            name, namespace, refresh_root, path, *options = args
            _apply_release(name, namespace, refresh_root, path, options)
    except (OSError, ValueError, KeyError, TypeError) as error:
        detail = (
            str(error)
            if isinstance(error, ReleaseError)
            else "invalid release read-back"
        )
        print(f"k3s_release_failed ({detail})", file=sys.stderr)
        if isinstance(error, UpgradeError):
            print(error.summary, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
