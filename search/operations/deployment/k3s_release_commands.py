"""Run Helm and kubectl for a k3s release and read back its route."""

import math
import os
import subprocess
import sys
import time

from search.operations.deployment.k3s_refresh_record import API, SLOT
from search.serialization import strict_json

HELM_WAIT_SECONDS = 300
HELM_COMMAND_SECONDS = HELM_WAIT_SECONDS + 60
# Ten revisions keep the incumbent, slot-sync, upgrade and rollback records.
HELM_HISTORY = ("--history-max", "10")
WAIT = ("--wait", "--timeout", f"{HELM_WAIT_SECONDS}s", *HELM_HISTORY)
COMMAND_TIMEOUT_GRACE = 10
RUN_SECONDS = 35 * 60
STDERR_LIMIT = 2048


class ReleaseError(ValueError):
    """Report a fixed release or rollback guard failure."""


def _require(condition, guard):
    if not condition:
        raise ReleaseError(guard)


def kubectl_wait(seconds, margin):
    """Reserve subprocess grace within the budget for a kubectl wait."""
    timeout = math.floor(seconds)
    wait = timeout - margin
    if wait <= 0:
        raise TimeoutError
    return f"--timeout={wait}s", timeout


def _run(tool, scope, args, timeout):
    # The pinned history limit must not come from the caller's environment.
    env = {k: v for k, v in os.environ.items() if k != "HELM_MAX_HISTORY"}
    try:
        return subprocess.run(
            [tool, *scope, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=timeout,
            env=env,
        ).stdout
    except (OSError, subprocess.SubprocessError) as error:
        if stderr := getattr(error, "stderr", None):
            detail = stderr[-STDERR_LIMIT:].decode(errors="replace").rstrip()
            print(f"{tool} {args[0]} stderr: {detail}", file=sys.stderr)
        raise ReleaseError(f"{tool} {args[0]} failed") from None


def _deployments(rows):
    return {
        row["metadata"]["name"]: row
        for row in rows
        if row["kind"] == "Deployment"
    }


def _template(row):
    return row["spec"]["template"]


def _api_container(row):
    [container] = [
        c for c in _template(row)["spec"]["containers"] if c["name"] == API
    ]
    return container


def _status(release):
    return release["info"]["status"]


class ReleaseCommands:
    """Hold one release's scope, commands and Service read-back."""

    def __init__(self, name, namespace, slot, manifest=None):
        self.name = name
        self.namespace = namespace
        self.scope = ("--namespace", namespace)
        self.slot = slot
        self.manifest = manifest
        self.routed = f"{API}-{slot}" if slot and slot != "seed" else None
        self.route = None
        self.resume = self.version_plan = None
        self.tail = 0
        self.deadline = time.monotonic() + RUN_SECONDS

    def budget(self, seconds, step):
        _require(
            time.monotonic() + seconds <= self.deadline,
            f"release run deadline before {step}",
        )

    def helm(self, *args, timeout=20):
        return _run("helm", self.scope, args, timeout)

    def helm_rollback(self, version, seconds):
        self.helm(
            "rollback",
            self.name,
            str(version),
            "--wait",
            "--timeout",
            f"{seconds}s",
            *HELM_HISTORY,
            timeout=seconds + COMMAND_TIMEOUT_GRACE,
        )

    def kube(self, *args, timeout=20):
        return _run("kubectl", self.scope, args, timeout)

    def status(self, *args, timeout=20):
        return strict_json(
            self.helm(
                "status", self.name, "-o", "json", *args, timeout=timeout
            )
        )

    def inventory(self, *, timeout=20):
        output = self.kube("get", "deployments", "-o", "json", timeout=timeout)
        return _deployments(strict_json(output)["items"])

    def check_route(self, *, timeout=20):
        output = self.kube(
            "get",
            "service",
            API,
            "-o",
            "json",
            "--ignore-not-found",
            timeout=timeout,
        )
        if not output and not self.slot:
            return None  # The initial install may not have a Service yet.
        service = strict_json(output)
        observed = service["metadata"]["uid"], service["spec"]["selector"]
        self.check_slot(observed[1])
        if self.slot:
            _require(
                self.route in (None, observed), "Service identity or selector"
            )
            self.route = observed
        return service

    def check_slot(self, selector):
        slot = selector.get(SLOT)
        if self.slot:
            _require(slot == self.slot, "Service slot")
        else:
            _require(
                slot in (None, "seed"),
                "non-seed Service selector requires a slot",
            )

    def route_selector(self):
        if (route := self.route) is None:
            raise ReleaseError("missing Service read-back")
        return route[1]

    def check_routed_deployment(self, row):
        selector = self.route_selector()
        labels = _template(row)["metadata"]["labels"]
        _require(
            row["spec"]["selector"]["matchLabels"].get(SLOT) == self.slot
            and all(
                labels.get(key) == value for key, value in selector.items()
            ),
            "routed Deployment selector",
        )
