"""Run the Helm release and the routed API image change as one transaction."""

import json
import os
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.operations.deployment.refresh import export as refresh_export
from depositarai.operations.deployment.refresh.record import (
    API,
    as_owner,
    read_record,
)
from depositarai.operations.deployment.refresh.timing import start_time
from depositarai.operations.deployment.release import refresh_binding
from depositarai.operations.deployment.release import units as release_units
from depositarai.operations.deployment.release.commands import (
    CLIENT_SIDE,
    COMMAND_TIMEOUT_GRACE,
    HELM_COMMAND_SECONDS,
    HELM_WAIT_SECONDS,
    WAIT,
    ReleaseError,
    _deployments,
    _require,
    _status,
    _template,
)
from depositarai.operations.deployment.release.preflight import (
    api_selector,
    read_release_workloads,
    release_workloads,
)
from depositarai.operations.deployment.release.verify import (
    VERSION_SECONDS,
    _check_version,
)
from depositarai.operations.shared import source_identity
from depositarai.serialization import strict_json

from .outcome import HALFWAY
from .rollout import (
    ROLLBACK_READBACK_SECONDS,
    ROLLBACK_RESTORE_SECONDS,
    ROLLBACK_SECONDS,
    Deployments,
    Rollout,
    _api_image,
    _check_spec,
    _image_values,
    _op,
    _patch,
    _remaining,
    _spec_patch,
)
from .visitor_data import record

CHART = "deploy/k3s/chart"
TRANSACTION_FLAGS = {
    "--atomic",
    "--rollback-on-failure",
    "--server-side",
    "--timeout",
    "--reset-values",
    "--reuse-values",
    "--reset-then-reuse-values",
    "--cleanup-on-fail",
    "--history-max",
    "--dry-run",
}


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


class UpgradeError(ReleaseError):
    """Keep the original diagnostic and the outcome of recovery together."""

    def __init__(self, error: Exception, failure: str, outcome: str):
        super().__init__(
            str(error)
            if isinstance(error, ReleaseError)
            else "invalid release read-back"
        )
        self.summary = f"{failure} and rollback {outcome}."


class Release(Rollout):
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
                api_selector(workloads) == self.route_selector(),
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
            CLIENT_SIDE,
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
        self.halfway = True
        self.stop_standbys(live)
        self.failure = "Helm failed"
        limit = f"for up to {HELM_WAIT_SECONDS // 60} minutes"
        print(f"Waiting for the Pods of the site, {limit}.", flush=True)
        # The rollback of a release needs an earlier one.
        alone = () if previous else ("--rollback-on-failure",)
        try:
            self.forward(
                (*command, *WAIT, *alone),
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
            self.halfway = outcome != "succeeded"
            raise UpgradeError(error, self.failure, outcome) from error
        record(self.namespace)
        return revision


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


def _apply_release(
    name: str,
    namespace: str,
    refresh_root: str,
    path: str,
    options: Sequence[str],
):
    workloads = read_release_workloads(Path(path), namespace)
    if not refresh_root:
        return _finish(Release(name, namespace, ""), workloads, options)
    # The release script holds the refresh root flock through completion.
    root = Path(refresh_root)
    with as_owner(root):
        fd = private_io.open_directory(root)
    try:
        with as_owner(root):
            active = refresh_binding.active_record(read_record(fd))
            refresh_binding.warn_before_refresh(active)
            # The website can't start without the folder that it mounts.
            download = refresh_export.offered(root).parent
            download.mkdir(mode=0o700, exist_ok=True)
        target = refresh_binding.target_revision(active)
        transaction = Release(
            name, namespace, active["slot"], active["manifest"], root
        )
        binding = (root, fd, active, target)
        return _finish(transaction, workloads, options, binding)
    finally:
        os.close(fd)


def _finish(
    transaction: Release,
    workloads: Sequence[Mapping[str, Any]],
    options: Sequence[str],
    binding: tuple[Path, int, Mapping[str, Any], str] | None = None,
):
    """Release, and return HALFWAY if nobody saw which version runs."""
    fields = {}
    try:
        revision = transaction.apply(workloads, options)
        if binding:
            refresh_binding.move_to(*binding)
            fields["refresh_source_revision"] = binding[-1]
        print(f"release_revision={revision}")
        _print_receipt(
            revision=revision,
            office_origin_template_changed=transaction.listener_changed,
            **fields,
        )
    except Exception as error:  # noqa: BLE001
        # Whatever it was, the status must say whether the site has changed.
        _print_error(error)
        return HALFWAY if transaction.halfway else 1
    return 0


def _print_receipt(**fields: str | int | bool):
    print(json.dumps({"release_receipt": fields}))


def _release_refresh_units(*paths: str | Path):
    checkout = Path.cwd()
    if len(paths) < 2:
        paths = (*release_units.installed_refresh(), *paths)
    python, config, *comparison = map(Path, paths)
    _require(python.is_file() and os.access(python, os.X_OK), "refresh Python")
    binding = release_units.refresh_settings(config, bounded=False)
    start = start_time(binding)
    rendered = release_units.render_units(checkout, python, config, start)
    release_units.require_absolute_paths(binding)
    directory = release_units.user_unit_directory()
    revision = source_identity.require_clean_revision(checkout)
    active = refresh_binding.served_by_refresh(
        binding["root"], seed=binding["seed"]
    )
    _require(active["revision"] == revision, "refresh binding revision")
    release_units.confirm_embedding_image(binding, *comparison)
    status, next_elapse = release_units.install_units(
        directory, rendered, start
    )
    print(f"refresh_units={status}")
    _print_receipt(
        refresh_source_revision=revision,
        refresh_units=status,
        refresh_next_elapse=next_elapse,
    )


def _print_error(error: Exception):
    detail = (
        str(error)
        if isinstance(error, ReleaseError)
        else "invalid release read-back"
    )
    print(f"k3s_release_failed ({detail})", file=sys.stderr)
    if isinstance(error, UpgradeError):
        print(error.summary, file=sys.stderr)


def main():
    try:
        args = sys.argv[1:]
        mode = args[0] if args else ""
        if mode == "--check-refresh-units":
            release_units.check_refresh_units(*args[1:])
        elif mode == "--refresh-units":
            _release_refresh_units(*args[1:])
        else:
            name, namespace, refresh_root, path, *options = args
            return _apply_release(name, namespace, refresh_root, path, options)
    except (OSError, ValueError, KeyError, TypeError) as error:
        _print_error(error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
