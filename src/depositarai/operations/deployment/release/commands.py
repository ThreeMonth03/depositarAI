"""Run Helm and kubectl for a k3s release and read back its route."""

from __future__ import annotations

import math
import os
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping, Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any

from depositarai.operations.deployment.refresh.record import API, SLOT
from depositarai.serialization import canonical_json, strict_json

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


def _require(condition: object, guard: str):
    if not condition:
        raise ReleaseError(guard)


def kubectl_wait(seconds: float, margin: int):
    """Reserve subprocess grace within the budget for a kubectl wait."""
    timeout = math.floor(seconds)
    wait = timeout - margin
    if wait <= 0:
        raise TimeoutError
    return f"--timeout={wait}s", timeout


def _run(
    tool: str,
    scope: Sequence[str],
    action: str,
    args: Sequence[str | Path],
    *,
    timeout: float,
    log_stderr: bool = True,
    env_extra: Mapping[str, str] | None = None,
):
    # The pinned history limit must not come from the caller's environment.
    env = {k: v for k, v in os.environ.items() if k != "HELM_MAX_HISTORY"}
    env.update(env_extra or {})
    try:
        return subprocess.run(
            [tool, *scope, action, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=timeout,
            env=env,
            # Where root acts as the refresh account, give up root for good.
            user=os.geteuid(),
            group=os.getegid(),
        ).stdout
    except (OSError, subprocess.SubprocessError) as error:
        if log_stderr and (stderr := getattr(error, "stderr", None)):
            detail = stderr[-STDERR_LIMIT:].decode(errors="replace").rstrip()
            print(f"{tool} {action} stderr: {detail}", file=sys.stderr)
        elif log_stderr and isinstance(error, OSError):
            print(f"{tool} {action}: {error}", file=sys.stderr)
        raise ReleaseError(f"{tool} {action} failed") from None


def _deployments(rows: Iterable[Mapping[str, Any]]):
    return {
        row["metadata"]["name"]: row
        for row in rows
        if row["kind"] == "Deployment"
    }


def _template(row: Mapping[str, Any]):
    return row["spec"]["template"]


def _config_references(template: Mapping[str, Any]):
    """Yield each mounted input, and whether its version counts."""
    for volume in template["spec"].get("volumes", ()):
        # The entry reads the maintenance switch while it runs.
        counts = volume.get("name") != "entry-mode"
        if "configMap" in volume:
            yield "configmap", volume["configMap"]["name"], counts
        elif "secret" in volume:
            yield "secret", volume["secret"]["secretName"], counts


def _api_container(row: Mapping[str, Any]):
    [container] = [
        c for c in _template(row)["spec"]["containers"] if c["name"] == API
    ]
    return container


def _status(release: Mapping[str, Any]):
    return release["info"]["status"]


class ReleaseCommands:
    """Hold one release's scope, commands and Service read-back."""

    def __init__(
        self,
        name: str,
        namespace: str,
        slot: str | None,
        manifest: str | None = None,
        root: Path | None = None,
    ):
        self.name = name
        self.namespace = namespace
        self.scope = ("--namespace", namespace)
        self.slot = slot
        self.manifest = manifest
        self.refresh_root = root
        self.routed = f"{API}-{slot}" if slot and slot != "seed" else None
        self.route = None
        self.resume = self.version_plan = None
        self.tail = 0
        self.deadline = time.monotonic() + RUN_SECONDS

    def budget(self, seconds: float, step: str):
        _require(
            time.monotonic() + seconds <= self.deadline,
            f"release run deadline before {step}",
        )

    def helm(self, action: str, *args: str, timeout: float = 20):
        return _run("helm", self.scope, action, args, timeout=timeout)

    def helm_rollback(self, version: int, seconds: int):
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

    def kube(
        self,
        action: str,
        *args: str,
        timeout: float = 20,
        log_stderr: bool = True,
    ):
        return _run(
            "kubectl",
            self.scope,
            action,
            args,
            timeout=timeout,
            log_stderr=log_stderr,
        )

    def status(self, *args: str, timeout: float = 20):
        return strict_json(
            self.helm(
                "status", self.name, "-o", "json", *args, timeout=timeout
            )
        )

    def inventory(self, *, timeout: float = 20):
        output = self.kube("get", "deployments", "-o", "json", timeout=timeout)
        return _deployments(strict_json(output)["items"])

    def pin_input_checksums(
        self, deployments: Mapping[str, Mapping[str, Any]]
    ):
        """Bind the release render to the mounted inputs' UIDs and versions."""
        options = []
        for name in ("office-origin", "public-edge"):
            if name not in deployments:
                continue
            template = _template(deployments[name])
            references = sorted(set(_config_references(template)))
            inputs = []
            for kind, reference, counts in references:
                output = self.kube(
                    "get",
                    kind,
                    reference,
                    "-o",
                    'jsonpath={.metadata.uid}{" "}{.metadata.resourceVersion}'
                    '{" "}{.immutable}',
                    log_stderr=False,
                )
                identity = output.decode().split()
                _require(
                    len(identity) == 2
                    or (
                        len(identity) == 3 and identity[2] in {"true", "false"}
                    ),
                    "missing mounted input identity",
                )
                # A server-side apply may change metadata. Immutable data
                # can only change with a new object, which has a new UID.
                immutable = identity[2:] == ["true"]
                known = (
                    identity[:2] if counts and not immutable else identity[:1]
                )
                inputs.append((kind, reference, known))
            checksum = sha256(canonical_json(inputs)).hexdigest()
            template["metadata"].setdefault("annotations", {})[
                "checksum/config"
            ] = checksum
            options.extend(
                ("--set-string", f"inputChecksums.{name}={checksum}")
            )
        return options

    def check_route(self, *, timeout: float = 20):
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

    def check_slot(self, selector: Mapping[str, str]):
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

    def check_routed_deployment(self, row: Mapping[str, Any]):
        selector = self.route_selector()
        labels = _template(row)["metadata"]["labels"]
        _require(
            row["spec"]["selector"]["matchLabels"].get(SLOT) == self.slot
            and all(
                labels.get(key) == value for key, value in selector.items()
            ),
            "routed Deployment selector",
        )
