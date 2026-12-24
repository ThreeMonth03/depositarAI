"""Run the Helm release and the routed API image change as one transaction."""

import json
import math
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from depositarai import private_io
from depositarai.operations.deployment.opensearch_tls import read_bounded
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh.record import (
    API,
    MAX_BYTES,
    STATE,
    as_owner,
    read_record,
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
    _check_version,
)
from depositarai.operations.shared import source_identity
from depositarai.serialization import strict_json

CHART = "deploy/k3s/chart"
REVISION = "SOURCE_REVISION"
# Reserve command overhead and time for Helm to settle.
ROUTED_ROLLOUT_MARGIN = 35
ROLLBACK_READBACK_SECONDS = 60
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


def _remaining(deadline):
    seconds = math.floor(deadline - time.monotonic())
    _require(seconds > 0, "release time budget")
    return seconds


def _check_options(options):
    for option in options:
        flag = option.partition("=")[0]
        _require(
            flag not in TRANSACTION_FLAGS
            and not flag.startswith(("--wait", "--force")),
            "Helm transaction option is managed by the release command",
        )


def _annotations(row):
    return _template(row)["metadata"].get("annotations") or {}


def _api_image(row):
    return _api_container(row)["image"]


def _image_fields(row):
    pod = _template(row)["spec"]
    return {
        f"/spec/template/spec/{group}/{index}": (c["name"], c["image"])
        for group in ("containers", "initContainers")
        for index, c in enumerate(pod.get(group, ()))
    }


def _image_values(release):
    return (release.get("config") or {}).get("images") or {}


def _op(op, path, value):
    return {"op": op, "path": path, "value": value}


def _patch(row, operations):
    identity = _op("test", "/metadata/uid", row["metadata"]["uid"])
    return (
        "patch",
        "deployment",
        row["metadata"]["name"],
        "--type=json",
        "-p",
        json.dumps([identity, *operations]),
    )


def _routed_settings(row):
    """Read the template settings that a release changes beside the image."""
    container = _api_container(row)
    grace = _template(row)["spec"].get("terminationGracePeriodSeconds", 30)
    pre_stop = (container.get("lifecycle") or {}).get("preStop")
    env = {item["name"]: item.get("value") for item in container["env"]}
    return grace, pre_stop, env.get(REVISION)


def _revision_env(container, revision):
    env = [item for item in container["env"] if item["name"] != REVISION]
    if revision is not None:
        env.append({"name": REVISION, "value": revision})
    return env


def _settings_patch(row, baseline, candidate, *, restore):
    observed = _routed_settings(row)
    before, after = _routed_settings(baseline), _routed_settings(candidate)
    _require(
        all(
            value in (old, new)
            for value, old, new in zip(observed, before, after, strict=True)
        ),
        "routed Deployment termination settings or revision",
    )
    grace, pre_stop, revision = before if restore else after
    pod = "/spec/template/spec"
    container = _api_container(row)
    index = _template(row)["spec"]["containers"].index(container)
    path = f"{pod}/containers/{index}"
    operations = []
    if grace != observed[0]:
        operations.append(
            _op("add", f"{pod}/terminationGracePeriodSeconds", grace)
        )
    if pre_stop != observed[1]:
        lifecycle = dict(container.get("lifecycle") or {})
        if pre_stop is None:
            lifecycle.pop("preStop")
        else:
            lifecycle["preStop"] = pre_stop
        if lifecycle:
            operations.append(_op("add", f"{path}/lifecycle", lifecycle))
        else:
            operations.append({"op": "remove", "path": f"{path}/lifecycle"})
    if revision != observed[2]:
        env = _revision_env(container, revision)
        operations.append(_op("add", f"{path}/env", env))
    if operations:
        operations.insert(0, _op("test", "/spec/template", _template(row)))
    return operations


def _routed_patch(row, baseline, candidate, *, restore=False):
    _require(
        row["metadata"]["uid"] == baseline["metadata"]["uid"],
        "routed Deployment identity",
    )
    original, target = _api_image(baseline), _api_image(candidate)
    image = original if restore else target
    fields = _image_fields(row)
    operations = _settings_patch(row, baseline, candidate, restore=restore)
    for path, (name, before) in _image_fields(baseline).items():
        if before != original:
            continue
        observed = fields.get(path, ("", ""))
        _require(
            observed in ((name, original), (name, target)),
            "routed Deployment container or image",
        )
        if observed[1] != image:
            operations.extend(
                (
                    _op("test", f"{path}/name", name),
                    _op("test", f"{path}/image", observed[1]),
                    _op("replace", f"{path}/image", image),
                )
            )
    return _patch(row, operations) if operations else None


class Release(SlotSync, RoutedVerification):
    def plan(self, rendered):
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
        api_patch = None
        if self.routed:
            baseline = live[self.routed]
            self.check_routed_deployment(baseline)
            api_patch = _routed_patch(baseline, baseline, rendered[API])
            if api_patch:
                changed[self.routed] = baseline["spec"]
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
        return previous, live, api_patch

    def scale_down_owners(self, live, scale_downs):
        if not scale_downs:
            return {}
        deployments_by_uid = {
            live[name]["metadata"]["uid"]: name for name in scale_downs
        }
        replica_sets = strict_json(
            self.kube("get", "replicasets", "-o", "json")
        )
        return replica_set_owners(replica_sets["items"], deployments_by_uid)

    def plan_budget(self, previous, live, candidate):
        verify = 0
        if candidate:
            rows = live[self.routed], candidate
            grace = max(_routed_settings(row)[0] for row in rows)
            verify = 20 + grace + ENDPOINT_MARGIN + VERSION_SECONDS
        upgrade = HELM_COMMAND_SECONDS + ROLLBACK_SECONDS if previous else 660
        self.tail = upgrade + verify
        sync = self.slot and (self.resume or _slot(previous) != self.slot)
        worst = RUN_SECONDS - (self.deadline - time.monotonic())
        worst += RENDER_SECONDS + self.tail + (SYNC_SECONDS if sync else 0)
        print(f"release_worst_case_seconds={math.ceil(worst)}", flush=True)

    def wait_started(self, job, revision, images):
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

    def rollout(self, name, watch_deadline):
        wait, timeout = kubectl_wait(
            _remaining(watch_deadline) + COMMAND_TIMEOUT_GRACE,
            COMMAND_TIMEOUT_GRACE,
        )
        self.kube(
            "rollout", "status", f"deployment/{name}", wait, timeout=timeout
        )

    def forward(self, command, revision, api_patch, images, *, timeout):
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
                    detail = (
                        str(error)
                        if isinstance(error, ReleaseError)
                        else type(error).__name__
                    )
                    print(f"release_helm=failed ({detail})", file=sys.stderr)
                else:
                    print("release_helm=completed", file=sys.stderr)
                raise
            job.result()
        current = self.status()
        _require(current["version"] == revision, "target Helm revision")
        _require(_status(current) == "deployed", "target Helm status")
        _require(_image_values(current) == images, "target Helm images")
        self.check_route()

    def verify_routed(self, baseline, candidate, version_plan):
        row = self.inventory()[self.routed]
        self.check_routed_deployment(row)
        _require(
            not _routed_patch(row, baseline, candidate),
            "routed API image, termination and revision read-back",
        )
        grace = max(_routed_settings(baseline)[0], _routed_settings(row)[0])
        peer = self.wait_endpoint(row, grace)
        _check_version(peer, *version_plan)

    def rollback_plan(self, previous, live, candidate):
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
        if self.routed:
            row, before = now[self.routed], live[self.routed]
            self.check_routed_deployment(row)
            patch = _routed_patch(row, before, candidate, restore=True)
        old = _deployments(
            release_workloads(saved["manifest"], self.namespace)
        )
        return patch, _saved_annotations(old, live, now)

    def restore_annotations(self, saved, failures, deadline):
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

    def verify_routed_rollback(self, before, candidate, deadline):
        self.rollout(self.routed, deadline - COMMAND_TIMEOUT_GRACE)
        row = self.inventory(timeout=min(20, _remaining(deadline)))[
            self.routed
        ]
        self.check_routed_deployment(row)
        wanted = row["spec"].get("replicas", 1)
        _require(
            not _routed_patch(row, before, candidate, restore=True)
            and 0 < wanted <= row["status"].get("readyReplicas", 0),
            "routed API rollback read-back",
        )

    def restore_helm(self, previous, deadline):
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

    def wait_annotation_rollouts(self, changed, deadline, failures):
        for name in changed:
            try:
                self.rollout(name, deadline - COMMAND_TIMEOUT_GRACE)
            except ReleaseError:
                failures.append(f"Deployment {name} annotations rollout")

    def rollback(self, previous, live, candidate):
        try:
            patch, saved = self.rollback_plan(previous, live, candidate)
        except (KeyError, TypeError, ValueError) as error:
            detail = (
                str(error)
                if isinstance(error, ReleaseError)
                else "rollback read-back"
            )
            print(f"release_rollback=refused ({detail})", file=sys.stderr)
            return
        deadline = time.monotonic() + ROLLBACK_SECONDS
        restore_deadline = (
            deadline - ROLLBACK_READBACK_SECONDS if self.routed else deadline
        )
        failures = []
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
            try:
                self.verify_routed_rollback(
                    live[self.routed], candidate, deadline
                )
            except (KeyError, TypeError, ValueError):
                failures.append("routed API rollout or read-back")
        self.wait_annotation_rollouts(changed, deadline, failures)
        result = "failed (" + ", ".join(failures) + ")" if failures else "ok"
        print(f"release_rollback={result}", file=sys.stderr)

    def preview(self, command, workloads):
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
                preview.get("config", {}).get("cutover", {}).get("refreshSlot")
                == self.slot,
                "planned Helm slot",
            )
        return _image_values(preview)

    def apply(self, workloads, options):
        _check_options(options)
        for row in workloads:
            if row["kind"] == "Service" and row["metadata"]["name"] == API:
                self.check_slot(row["spec"]["selector"])
        rendered = _deployments(workloads)
        options = (*options, *self.pin_input_checksums(rendered))
        previous, live, api_patch = self.plan(rendered)
        candidate = rendered[API] if self.routed else None
        if candidate:
            self.version_plan = self.read_versions(live[self.routed])
        self.plan_budget(previous, live, candidate)
        if self.resume:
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
        return self.upgrade(
            command, previous, live, candidate, api_patch, images
        )

    def upgrade(self, command, previous, live, candidate, api_patch, images):
        baseline = live.get(self.routed)
        if self.slot:
            previous = self.sync_slot(previous)
        revision = previous["version"] + 1 if previous else 1
        self.budget(self.tail, "Helm upgrade")
        try:
            self.forward(
                (*command, *WAIT, *(() if previous else ("--atomic",))),
                revision,
                api_patch,
                images,
                timeout=HELM_COMMAND_SECONDS if previous else 660,
            )
            if candidate:
                self.verify_routed(baseline, candidate, self.version_plan)
        except (ValueError, KeyError, TypeError):
            if previous:
                self.rollback(previous, live, candidate)
            raise
        return revision


def _office_origin_change(rendered, old, live):
    name = "office-origin"
    if name not in rendered:
        return name in old or name in live
    return (
        name not in old
        or name not in live
        or _template(rendered[name]) != _template(old[name])
    )


def _changed_deployments(rendered, old, live):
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


def _saved_annotations(old, live, now):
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


def _annotation_patch(row, desired):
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


def _active_record(record):
    slot = record["active"]["slot"]
    _require(
        "pending" not in record and re.fullmatch(r"seed|[0-9a-f]{16}", slot),
        "refresh journal active slot",
    )
    return record["active"]


def _refresh_active(root, *, seed=None):
    fd = private_io.open_directory(Path(root))
    try:
        record = read_record(fd)
    except FileNotFoundError:
        if seed is None:
            raise
        record = {"active": {**seed, "slot": "seed"}}
    finally:
        os.close(fd)
    return _active_record(record)


def _binding_target(active):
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


def _move_refresh_binding(root, fd, active, target):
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


def _apply_release(name, namespace, refresh_root, path, options):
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


def _print_receipt(**fields):
    print(json.dumps({"release_receipt": fields}))


def _check_refresh_units(refresh_root):
    """Refuse a running refresh, and name the units that will change."""
    with as_owner(refresh_root):
        python, config = release_units.installed_refresh()
        release_units.require_absolute_paths(
            strict_json(read_bounded(config, MAX_BYTES))
        )
        release_units.require_stopped_refresh()
        drift = release_units.unit_drift(
            release_units.user_unit_directory(),
            release_units.render_units(Path.cwd(), python, config),
        )
    print(json.dumps({"refresh_unit_drift": drift}))


def _release_refresh_units(*paths):
    checkout = Path.cwd()
    if len(paths) < 2:
        paths = (*release_units.installed_refresh(), *paths)
    python, config, *comparison = map(Path, paths)
    rendered = release_units.render_units(checkout, python, config)
    _require(python.is_file() and os.access(python, os.X_OK), "refresh Python")
    binding = strict_json(config.read_bytes())
    release_units.require_absolute_paths(binding)
    directory = release_units.user_unit_directory()
    revision = source_identity.require_clean_revision(checkout)
    active = _refresh_active(binding["root"], seed=binding["seed"])
    _require(active["revision"] == revision, "refresh binding revision")
    release_units.require_vector_comparison(binding, *comparison)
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
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
