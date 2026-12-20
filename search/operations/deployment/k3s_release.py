"""Run the Helm release and the routed API image change as one transaction."""

import json
import math
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from search.operations.deployment.k3s_capacity import evaluate_capacity
from search.operations.deployment.k3s_preflight import (
    read_release_workloads,
    release_workloads,
)
from search.operations.deployment.k3s_refresh_record import API, SLOT
from search.serialization import strict_json

CHART = "deploy/k3s/chart"
HELM_WAIT_SECONDS = 300
WAIT = ("--wait", "--timeout", f"{HELM_WAIT_SECONDS}s")
# Leave the old Pod's 30 s termination grace plus time for command overhead.
ROUTED_ROLLOUT_MARGIN = 35
ROLLBACK_SECONDS = HELM_WAIT_SECONDS + 60
STDERR_LIMIT = 2048
TRANSACTION_FLAGS = {
    "--atomic",
    "--rollback-on-failure",
    "--timeout",
    "--reset-values",
    "--reuse-values",
    "--reset-then-reuse-values",
    "--cleanup-on-fail",
}


class ReleaseError(ValueError):
    """Report a fixed release or rollback guard failure."""


def _require(condition, guard):
    if not condition:
        raise ReleaseError(guard)


def _run(tool, scope, args, timeout):
    try:
        return subprocess.run(
            [tool, *scope, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=timeout,
        ).stdout
    except (OSError, subprocess.SubprocessError) as error:
        if stderr := getattr(error, "stderr", None):
            detail = stderr[-STDERR_LIMIT:].decode(errors="replace").rstrip()
            print(f"{tool} {args[0]} stderr: {detail}", file=sys.stderr)
        raise ReleaseError(f"{tool} {args[0]} failed") from None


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


def _deployments(rows):
    return {
        row["metadata"]["name"]: row
        for row in rows
        if row["kind"] == "Deployment"
    }


def _template(row):
    return row["spec"]["template"]


def _annotations(row):
    return _template(row)["metadata"].get("annotations") or {}


def _api_image(row):
    [image] = [
        c["image"]
        for c in _template(row)["spec"]["containers"]
        if c["name"] == API
    ]
    return image


def _image_fields(row):
    pod = _template(row)["spec"]
    return {
        f"/spec/template/spec/{group}/{index}": (c["name"], c["image"])
        for group in ("containers", "initContainers")
        for index, c in enumerate(pod.get(group, ()))
    }


def _image_values(release):
    return (release.get("config") or {}).get("images") or {}


def _status(release):
    return release["info"]["status"]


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


def _image_patch(row, baseline, image, candidate):
    _require(
        row["metadata"]["uid"] == baseline["metadata"]["uid"],
        "routed Deployment identity",
    )
    original = _api_image(baseline)
    fields = _image_fields(row)
    operations = []
    for path, (name, before) in _image_fields(baseline).items():
        if before != original:
            continue
        observed = fields.get(path, ("", ""))
        _require(
            observed in ((name, original), (name, candidate)),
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


class Release:
    def __init__(self, name, namespace, slot):
        self.name = name
        self.namespace = namespace
        self.scope = ("--namespace", namespace)
        self.slot = slot
        self.routed = f"{API}-{slot}" if slot and slot != "seed" else None
        self.route = None

    def helm(self, *args, timeout=20):
        return _run("helm", self.scope, args, timeout)

    def kube(self, *args, timeout=20):
        return _run("kubectl", self.scope, args, timeout)

    def status(self, *args):
        return strict_json(self.helm("status", self.name, "-o", "json", *args))

    def inventory(self, *, timeout=20):
        output = self.kube("get", "deployments", "-o", "json", timeout=timeout)
        return _deployments(strict_json(output)["items"])

    def check_route(self):
        output = self.kube(
            "get", "service", API, "-o", "json", "--ignore-not-found"
        )
        if not output and not self.slot:
            return  # The initial install may not have a Service yet.
        service = strict_json(output)
        observed = service["metadata"]["uid"], service["spec"]["selector"]
        self.check_slot(observed[1])
        if self.slot:
            _require(
                self.route in (None, observed), "Service identity or selector"
            )
            self.route = observed

    def check_slot(self, selector):
        slot = selector.get(SLOT)
        if self.slot:
            _require(slot == self.slot, "Service slot")
        else:
            _require(
                slot in (None, "seed"),
                "non-seed Service selector requires a slot",
            )

    def check_routed_deployment(self, row):
        if (route := self.route) is None:
            raise ReleaseError("missing Service read-back")
        labels = _template(row)["metadata"]["labels"]
        _require(
            row["spec"]["selector"]["matchLabels"].get(SLOT) == self.slot
            and all(
                labels.get(key) == value for key, value in route[1].items()
            ),
            "routed Deployment selector",
        )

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
            _require(_status(previous) == "deployed", "incumbent Helm status")
            old = _deployments(
                release_workloads(previous["manifest"], self.namespace)
            )
        live = self.inventory()
        self.check_route()
        changed = _changed_deployments(rendered, old, live)
        if self.routed:
            self.check_routed_deployment(live[self.routed])
            if _api_image(live[self.routed]) != _api_image(rendered[API]):
                changed[self.routed] = live[self.routed]["spec"]
        report = evaluate_capacity(
            strict_json(self.kube("get", "nodes", "-o", "json")),
            strict_json(
                self.kube("get", "pods", "--all-namespaces", "-o", "json")
            ),
            self.namespace,
            changed,
            {
                name: row["spec"].get("replicas", 1)
                for name, row in live.items()
            },
        )
        print(json.dumps(report), flush=True)
        _require(not report["reasons"], "scheduler capacity")
        return previous, old, live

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

    def rollout(self, deadline):
        seconds = _remaining(deadline)
        self.kube(
            "rollout",
            "status",
            f"deployment/{self.routed}",
            f"--timeout={seconds}s",
            timeout=seconds,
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
                    self.rollout(deadline)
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

    def rollback_plan(self, previous, old, live, image):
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
            patch = _image_patch(row, before, _api_image(before), image)
        return patch, _saved_annotations(old, live, now)

    def restore_annotations(self, saved, failures):
        current = self.inventory()
        for name, (uid, desired) in saved.items():
            try:
                row = current[name]
                _require(
                    uid in (None, row["metadata"]["uid"]),
                    "rollback Deployment identity",
                )
                if _annotations(row) != desired:
                    self.kube(*_annotation_patch(row, desired))
            except (KeyError, TypeError, ValueError):
                failures.append(f"Deployment {name} annotations restore")
        observed = self.inventory()
        _require(
            all(
                uid in (None, observed[name]["metadata"]["uid"])
                and _annotations(observed[name]) == desired
                for name, (uid, desired) in saved.items()
            ),
            "Deployment annotations read-back",
        )

    def verify_routed_rollback(self, before, candidate, deadline):
        self.rollout(deadline)
        row = self.inventory(timeout=min(20, _remaining(deadline)))[
            self.routed
        ]
        self.check_routed_deployment(row)
        wanted = row["spec"].get("replicas", 1)
        _require(
            not _image_patch(row, before, _api_image(before), candidate)
            and 0 < wanted <= row["status"].get("readyReplicas", 0),
            "routed API rollback read-back",
        )

    def rollback(self, previous, old, live, image):
        try:
            patch, saved = self.rollback_plan(previous, old, live, image)
        except (KeyError, TypeError, ValueError) as error:
            detail = (
                str(error)
                if isinstance(error, ReleaseError)
                else "rollback read-back"
            )
            print(f"release_rollback=refused ({detail})", file=sys.stderr)
            return
        deadline = time.monotonic() + ROLLBACK_SECONDS
        failures = []
        if patch:
            try:
                self.kube(*patch)
            except ReleaseError:
                failures.append("routed API image restore")
        try:
            self.helm(
                "rollback",
                self.name,
                str(previous["version"]),
                *WAIT,
                timeout=_remaining(deadline),
            )
            restored = self.status()
            _require(
                restored["version"] == previous["version"] + 2
                and _status(restored) == "deployed"
                and restored.get("config") == previous.get("config"),
                "Helm rollback read-back",
            )
        except (KeyError, TypeError, ValueError):
            failures.append("Helm rollback")
        # Helm's three-way rollback can remove the whole annotations map.
        # Restore the saved values once, using fresh resource versions.
        if saved:
            try:
                self.restore_annotations(saved, failures)
            except (KeyError, TypeError, ValueError):
                failures.append("Deployment annotations read-back")
        if self.routed:
            try:
                self.verify_routed_rollback(live[self.routed], image, deadline)
            except (KeyError, TypeError, ValueError):
                failures.append("routed API rollout or read-back")
        result = "failed (" + ", ".join(failures) + ")" if failures else "ok"
        print(f"release_rollback={result}", file=sys.stderr)

    def apply(self, workloads, options):
        _check_options(options)
        for row in workloads:
            if row["kind"] == "Service" and row["metadata"]["name"] == API:
                self.check_slot(row["spec"]["selector"])
        rendered = _deployments(workloads)
        previous, old, live = self.plan(rendered)
        command = ("upgrade", "--install", self.name, CHART, *options)
        values_policy = ("--reset-values",) if previous else ()
        preview = strict_json(
            self.helm(
                *command,
                *values_policy,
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
        images = _image_values(preview)
        image = _api_image(rendered[API]) if self.routed else None
        _require(
            not self.routed or images.get(API) == image, "planned API image"
        )
        baseline = live.get(self.routed)
        api_patch = (
            _image_patch(baseline, baseline, image, image)
            if baseline
            else None
        )
        revision = previous["version"] + 1 if previous else 1
        try:
            self.forward(
                (*command, *WAIT, *(values_policy or ("--atomic",))),
                revision,
                api_patch,
                images,
                timeout=ROLLBACK_SECONDS if previous else 660,
            )
            if api_patch:
                row = self.inventory()[self.routed]
                self.check_routed_deployment(row)
                _require(
                    not _image_patch(row, baseline, image, image),
                    "routed API image read-back",
                )
        except (ValueError, KeyError, TypeError):
            if previous:
                self.rollback(previous, old, live, image)
            raise
        print(f"release_revision={revision}")


def _changed_deployments(rendered, old, live):
    changed = {}
    for name, row in rendered.items():
        spec = row["spec"]
        if name not in old or name not in live:
            changed[name] = spec
            continue
        if _template(row) != _template(old[name]) or spec.get(
            "replicas", 1
        ) > live[name]["spec"].get("replicas", 1):
            strategy = spec.get("strategy")
            if strategy == old[name]["spec"].get("strategy"):
                strategy = live[name]["spec"].get("strategy")
            changed[name] = {**spec, "strategy": strategy}
    return changed


def _saved_annotations(old, live, now):
    saved = {}
    for name, manifest in old.items():
        if name not in live:
            continue
        before = live[name]
        desired = _annotations(before)
        current = now.get(name)
        if current is None:
            _require(
                desired == _annotations(manifest),
                f"rollback missing annotated Deployment {name}",
            )
        else:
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


def main():
    try:
        name, namespace, slot, path, *options = sys.argv[1:]
        Release(name, namespace, slot).apply(
            read_release_workloads(Path(path), namespace), options
        )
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
