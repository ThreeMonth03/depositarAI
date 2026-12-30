"""Run Helm and kubectl for a k3s release and read back its route."""

from __future__ import annotations

import math
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from depositarai.operations.deployment.refresh.record import (
    API,
    FIRST_SLOTS,
    SLOT,
)
from depositarai.operations.deployment.refresh.record import (
    name as deployment_name,
)
from depositarai.operations.shared.paths import repository_root
from depositarai.operations.shared.source_identity import run_captured_command
from depositarai.serialization import canonical_json, strict_json

from . import helm_errors

HELM_WAIT_SECONDS = 300
HELM_COMMAND_SECONDS = HELM_WAIT_SECONDS + 60
# Keep the running release, selector update, upgrade and rollback records.
HELM_HISTORY = ("--history-max", "10")
# Helm 3 defaults to deployed and failed. Helm 4 removed list --all.
HELM_STATES = (
    "--deployed",
    "--failed",
    "--pending",
    "--uninstalling",
    "--uninstalled",
    "--superseded",
)
# Helm 4 has a second way of changing objects. It stops at each field that the
# refresh, a release or an operator has set. So all sites keep the first way.
CLIENT_SIDE = "--server-side=false"
WAIT = ("--wait", "--timeout", f"{HELM_WAIT_SECONDS}s", *HELM_HISTORY)
COMMAND_TIMEOUT_GRACE = 10
RUN_SECONDS = 35 * 60
STDERR_LIMIT = 2048


def _probe(*argv: str):
    """Read a local tool's answer without showing its errors or arguments."""
    try:
        result = run_captured_command(argv, timeout=4)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""
    return result.stdout.strip() if not result.returncode else ""


def _versions():
    number = r"(v[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,4})"
    k3s = re.fullmatch(
        rf"k3s version {number}(\+k3s[0-9]{{1,3}})?"
        r"(?: \([0-9a-f]{7,40}\))?",
        _probe("k3s", "--version").partition("\n")[0],
    )
    helm = re.fullmatch(
        rf"{number}(?:\+g[0-9a-f]{{7,40}})?",
        _probe("helm", "version", "--short"),
    )
    return (
        k3s[1] + (k3s[2] or "") if k3s else "?",
        helm[1] if helm else "?",
    )


def _cards():
    memory = _probe(
        "nvidia-smi",
        "--query-gpu=memory.total",
        "--format=csv,noheader,nounits",
    )
    if memory == "No devices were found":
        return "0", "-"
    sizes = memory.split("\n")
    if len(sizes) > 64 or not all(
        re.fullmatch(r"[1-9][0-9]{0,5}", size) for size in sizes
    ):
        return "?", "?"
    return str(len(sizes)), ",".join(sizes)


@dataclass
class Support:
    """Only fixed steps, a digest and bounded tool fields may go public."""

    step: str
    revision: str = ""

    def report(self, status: int):
        step = (
            self.step
            if self.step
            in {
                "install.settings",
                "install.prepare",
                "install.catalog",
                "install.release",
                "install.refresh",
                "install.warm",
                "release.start",
                "release.checkout",
                "release.settings",
                "release.images",
                "release.refresh",
                "release.pull",
                "release.certificates",
                "release.upgrade",
                "release.launch",
            }
            else "?"
        )
        revision = self.revision or _probe("git", "rev-parse", "HEAD")
        if not re.fullmatch(r"[a-f0-9]{40}", revision):
            revision = "?"
        outcome = "interrupted" if status == 130 else "failed"
        k3s, helm = _versions()
        count, memory = _cards()
        print(
            f"depositarAI step={step} outcome={outcome} commit={revision} "
            f"k3s={k3s} helm={helm} cards={count} MiB={memory}",
            file=sys.stderr,
        )


class ReleaseError(ValueError):
    """Report a fixed release or rollback guard failure."""


class MissingToolError(ReleaseError):
    """The shell doesn't find Helm or kubectl, whatever the site is like."""


def missing_tool(tool: str) -> MissingToolError:
    return MissingToolError(
        f'{tool} isn\'t on your PATH. Follow "Set the names" in '
        "docs/guide/operations/install.md. If make release made your site, "
        'follow "Names in the commands" in docs/guide/operations.md.'
    )


def _require(condition: object, guard: str):
    if not condition:
        raise ReleaseError(guard)


def template_version():
    """Render against the site's schemas, independent of Helm's defaults."""
    tools = repository_root() / "scripts/ci/install/tools.env"
    version = re.search(r"(?m)^k3s_schema_version=(\S+)$", tools.read_text())
    if version is None:
        raise ReleaseError("k3s_schema_version")
    return "--kube-version", version[1]


def kubectl_wait(seconds: float, margin: int):
    """Reserve subprocess grace within the budget for a kubectl wait."""
    timeout = math.floor(seconds)
    wait = timeout - margin
    if wait <= 0:
        raise TimeoutError
    return f"--timeout={wait}s", timeout


def _diagnostic(
    tool: str,
    action: str,
    error: Exception,
    log_stderr: bool | Callable[[bytes], str],
):
    stderr = getattr(error, "stderr", None)
    if isinstance(error, OSError):
        print(f"Cannot start {tool}: {error.strerror}", file=sys.stderr)
    elif tool == "helm":
        if isinstance(error, subprocess.TimeoutExpired):
            stderr = b"timed out waiting"
        explain = log_stderr if callable(log_stderr) else helm_errors.explain
        print(explain(stderr or b""), file=sys.stderr)
    elif stderr:
        detail = stderr[-STDERR_LIMIT:].decode(errors="replace").rstrip()
        print(f"{tool} {action} stderr: {detail}", file=sys.stderr)


def _run(
    tool: str,
    scope: Sequence[str],
    action: str,
    args: Sequence[str | Path],
    *,
    timeout: float,
    log_stderr: bool | Callable[[bytes], str] = True,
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
    except FileNotFoundError:
        raise missing_tool(tool) from None
    except (OSError, subprocess.SubprocessError) as error:
        if log_stderr:
            _diagnostic(tool, action, error, log_stderr)
        raise ReleaseError(f"{tool} {action} failed") from None


def get(namespace: str, *what: str, output: str):
    """Return an object as kubectl prints it, or nothing if it is missing."""
    arguments = (*what, "--ignore-not-found", "-o", output)
    scope = ("--namespace", namespace)
    return _run(
        "kubectl",
        scope,
        "get",
        arguments,
        timeout=20,
        log_stderr=what[0] != "secret",
    )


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


def api_container(template: Mapping[str, Any]):
    [container] = [
        c for c in template["spec"]["containers"] if c["name"] == API
    ]
    return container


def _api_container(row: Mapping[str, Any]):
    return api_container(_template(row))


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
        self.routed = (
            deployment_name(slot) if slot and slot not in FIRST_SLOTS else None
        )
        self.route = None
        self.resume = self.version_plan = None
        # Helm and the search API had different versions at the start.
        self.mixed = False
        # Nobody has seen since the last change which version runs.
        self.halfway = False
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
            CLIENT_SIDE,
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
        """Read what Helm has stored about a revision."""
        output = self.helm(
            "status", self.name, "-o", "json", *args, timeout=timeout
        )
        release = strict_json(output)
        # Helm 4 adds the live objects, which differ from call to call.
        release["info"].pop("resources", None)
        return release

    def items(self, resource: str, *filters: str, timeout: float):
        output = self.kube(
            "get", resource, *filters, "-o", "json", timeout=timeout
        )
        return strict_json(output)["items"]

    def inventory(self, *, timeout: float = 20):
        return _deployments(self.items("deployments", timeout=timeout))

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
                slot in (None, *FIRST_SLOTS),
                "Service selector for a later copy requires a slot",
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


if __name__ == "__main__":
    Support(sys.argv[1], sys.argv[3]).report(int(sys.argv[2]))
