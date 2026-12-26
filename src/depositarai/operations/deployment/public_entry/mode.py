"""Close, open or limit the public entry without a release."""

import argparse
import json
import os
import time
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from depositarai.operations.deployment.release import settings
from depositarai.operations.deployment.release.commands import (
    ReleaseError,
    _require,
)
from depositarai.serialization import strict_json

from .policy import MODE_OPEN_FILE

SELECTOR = "app.kubernetes.io/component=public-edge"
UNCONFIRMED = "Check the public address and run the command again."


def _change(switch: Mapping[str, Any], action: str):
    """Move the selected quotas out of the way while the entry is closed."""
    data = switch["data"]
    if action in ("close", "open"):
        source, target = ("open", "previous")
        if action == "open":
            source, target = target, source
        if source not in data:
            return data.get("open"), None
        change = {
            "op": "move",
            "from": "/data/" + source,
            "path": "/data/" + target,
        }
        return data[source] if target == "open" else None, change

    _require("open" in data, "Open the entry first.")
    value = "tightened" if action == "limit" else "normal"
    return value, {"op": "replace", "path": "/data/open", "value": value}


def _sync(scope: tuple[str, str], expected: str | None):
    """Ask kubelet to project the change now and check each running edge."""
    raw = settings._run(
        "kubectl",
        scope,
        "get",
        ("pods", "-l", SELECTOR, "-o", "json"),
        timeout=5,
    )
    pods = [
        row["metadata"]["name"]
        for row in strict_json(raw)["items"]
        if row.get("status", {}).get("phase") == "Running"
    ]
    _require(pods, UNCONFIRMED)
    # A Pod annotation prompts a sync without changing its Deployment.
    annotation = "io.depositar.ai/entry-sync=" + uuid4().hex
    for pod in pods:
        settings._run(
            "kubectl",
            scope,
            "annotate",
            ("pod", pod, annotation, "--overwrite"),
            timeout=5,
        )
    for pod in pods:
        _confirm(scope, pod, expected)


def _confirm(scope: tuple[str, str], pod: str, expected: str | None):
    # The volume is read-only. Check the projected file, not the API copy.
    check = (
        'test "$(cat "$1")" = "$2"'
        if expected
        else 'test ! -e "$1" && test -f "${1%/*}/previous"'
    )
    # An old or custom nginx configuration might mount the file but ignore it.
    check = (
        r"""grep -Fq "set \$entry_open '$1';" /etc/nginx/nginx.conf && """
        + check
    )
    command = (
        pod,
        "-c",
        "public-edge",
        "--",
        "sh",
        "-ec",
        check,
        "entry",
        MODE_OPEN_FILE,
        expected or "",
    )
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        try:
            settings._run(
                "kubectl", scope, "exec", command, timeout=5, log_stderr=False
            )
        except ReleaseError:
            time.sleep(0.25)
        else:
            return
    raise ReleaseError(UNCONFIRMED)


def change(namespace: str, release: str, action: str):
    scope = ("--namespace", namespace)
    raw = settings._run(
        "helm", scope, "get", ("values", release, "-o", "json"), timeout=5
    )
    values = strict_json(raw)
    name = values["inputs"]["entryMode"]
    switch = settings.entry_mode(namespace, name)
    expected, operation = _change(switch, action)
    if expected == "tightened":
        _require(
            values.get("entryPolicy", {}).get("tightened_quotas"),
            "Set entryPolicy.tightened_quotas first.",
        )
    if operation:
        test = {
            "op": "test",
            "path": "/metadata/resourceVersion",
            "value": switch["metadata"]["resourceVersion"],
        }
        settings._run(
            "kubectl",
            scope,
            "patch",
            (
                "configmap",
                name,
                "--type=json",
                "--patch",
                json.dumps([test, operation]),
            ),
            timeout=5,
        )
    _sync(scope, expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("close", "open", "limit", "normal"))
    action = parser.parse_args().action
    try:
        change(
            os.environ["SITE_NAMESPACE"], os.environ["HELM_RELEASE"], action
        )
    except ReleaseError as error:
        parser.exit(1, f"{error}\n")
    except (KeyError, TypeError, ValueError):
        parser.exit(1, UNCONFIRMED + "\n")
    return 0
