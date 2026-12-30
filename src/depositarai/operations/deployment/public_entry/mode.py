"""Close or open the entry, or change its quotas or the AI summaries."""

import argparse
import fcntl
import json
import os
import time
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

from depositarai.operations.deployment.release import commands, settings
from depositarai.operations.deployment.release.commands import (
    ReleaseError,
    _require,
)
from depositarai.serialization import strict_json

from .policy import MODE_OPEN_FILE, SUMMARY_MODE_FILE

# What the cluster stores for each of the two actions on the AI summaries.
SUMMARIES = {
    "summaries-on-request": "manual",
    "summaries-automatic": "automatic",
}
# Remove after 2027-03-31: notes of operators still have these words.
OLD = {stored: action for action, stored in SUMMARIES.items()}
UNCONFIRMED = "Check the public address and run the command again."
LOCKED = "The site folder is locked. Try again later.\n"
# Nothing on the site's own machine is as fast, because it needs no lock.
AT_ONCE = """\
To shut visitors out now, run this on the machine in front. Set
EDGE_TLS_VM_DIR there to the folder of the running proxy.
  echo unknown > "${EDGE_TLS_VM_DIR:?}/maintenance"
Then open the site from the computer of a visitor. It must answer with 503.
A search that is already under way can still finish.
"""


def _change(switch: Mapping[str, Any], action: str):
    """Move the selected quotas out of the way while the entry is closed."""
    data = switch["data"]
    if action in SUMMARIES:
        value = SUMMARIES[action]
        return value, {"op": "add", "path": "/data/summary", "value": value}
    if action == "open" and "open" in data:
        return data["open"], None
    if action == "open" and "previous" not in data:
        return "normal", {"op": "add", "path": "/data/open", "value": "normal"}
    if action in ("close", "open"):
        source, target = (
            ("open", "previous") if action == "close" else ("previous", "open")
        )
        if source not in data:
            return None, None
        change = {
            "op": "move",
            "from": "/data/" + source,
            "path": "/data/" + target,
        }
        return data.get("previous") if action == "open" else None, change

    _require("open" in data, "Open the entry first.")
    value = "tightened" if action == "limit" else "normal"
    if data["open"] == value:
        return value, None
    return value, {"op": "replace", "path": "/data/open", "value": value}


def _running(scope: tuple[str, str], component: str):
    """Return the running Pods, without those that are going away."""
    raw = commands._run(
        "kubectl",
        scope,
        "get",
        (
            "pods",
            "-l",
            ("app.kubernetes.io/component=" + component),
            "-o",
            "json",
        ),
        timeout=5,
    )
    return {
        row["metadata"]["name"]
        for row in strict_json(raw)["items"]
        if row.get("status", {}).get("phase") == "Running"
        and "deletionTimestamp" not in row["metadata"]
    }


def _sync(scope: tuple[str, str], expected: str | None):
    """Wait until each Pod of the newest list has confirmed the change."""
    component = "web" if expected in SUMMARIES.values() else "public-edge"
    confirmed: set[str] = set()
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        pods = _running(scope, component)
        if pods and pods <= confirmed:
            return
        for pod in pods - confirmed:
            with suppress(ReleaseError):
                _confirm(scope, pod, expected, component)
                confirmed.add(pod)
        time.sleep(0.25)
    raise ReleaseError(UNCONFIRMED)


def _confirm(
    scope: tuple[str, str], pod: str, expected: str | None, component: str
):
    """Ask kubelet to project the change now, and fail if it isn't there."""
    # A Pod annotation prompts a sync without changing its Deployment.
    annotation = "io.depositar.ai/entry-sync=" + uuid4().hex
    commands._run(
        "kubectl",
        scope,
        "annotate",
        ("pod", pod, annotation, "--overwrite"),
        timeout=5,
    )
    # The volume is read-only. Check the projected file, not the API copy.
    check = 'test "$(cat "$1")" = "$2"' if expected else 'test ! -e "$1"'
    if component == "web":
        file = SUMMARY_MODE_FILE
        check = 'test "$WEB_SUMMARY_MODE_FILE" = "$1" && ' + check
    else:
        file = MODE_OPEN_FILE
        check = (
            r"""grep -Fq "set \$entry_open '$1';" /etc/nginx/nginx.conf && """
            + check
        )
    command = (
        pod,
        "-c",
        component,
        "--",
        "sh",
        "-ec",
        check,
        "entry",
        file,
        expected or "",
    )
    commands._run(
        "kubectl", scope, "exec", command, timeout=5, log_stderr=False
    )


def _values(scope: tuple[str, str], release: str):
    raw = commands._run(
        "helm",
        scope,
        "get",
        ("values", release, "--all", "-o", "json"),
        timeout=5,
    )
    return strict_json(raw)


def _folder(values: Mapping[str, Any]):
    folder = values.get("storage", {}).get("folder") or os.environ.get(
        "REFRESH_ROOT"
    )
    if not isinstance(folder, str) or not Path(folder).is_absolute():
        raise ReleaseError("Set REFRESH_ROOT to the site folder.")
    return Path(folder)


def change(namespace: str, release: str, action: str):
    scope = ("--namespace", namespace)
    folder = _folder(_values(scope, release))
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        values = _values(scope, release)
        _require(
            _folder(values) == folder, "The site folder changed. Try again."
        )
        _apply(scope, values, action)
    finally:
        os.close(fd)


def _apply(scope: tuple[str, str], values: Mapping[str, Any], action: str):
    name = values["inputs"]["entryMode"]
    switch = settings.entry_mode(scope[1], name)
    expected, operation = _change(switch, action)
    if expected == "tightened":
        _require(
            values.get("entryPolicy", {}).get("tightened_quotas"),
            "Set entryPolicy.tightened_quotas first.",
        )
    if operation and not switch["data"]:
        key = operation["path"].split("/")[-1]
        operation = {"op": "add", "path": "/data", "value": {key: expected}}
    try:
        _write(scope, name, switch, operation)
        _sync(scope, expected)
    except (ReleaseError, OSError, KeyError, TypeError, ValueError):
        raise ReleaseError(UNCONFIRMED) from None
    if expected in SUMMARIES.values():
        print(
            "Summaries only when a visitor asks for one."
            if expected == "manual"
            else "Summaries for each search with good results."
        )
        if settings.summaries_enabled(values) is False:
            print("This site writes no summaries: its settings turn them off.")
        return
    print(
        {
            None: "Entry closed.",
            "normal": "Entry open. Normal quotas.",
            "tightened": "Entry open. Tightened quotas.",
        }[expected]
    )


def _write(
    scope: tuple[str, str],
    name: str,
    switch: Mapping[str, Any],
    operation: Mapping[str, Any] | None,
):
    if operation:
        test = {
            "op": "test",
            "path": "/metadata/resourceVersion",
            "value": switch["metadata"]["resourceVersion"],
        }
        commands._run(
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


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "close   Close the public entry.\n"
            "open    Open it again, with the quotas from before.\n"
            "limit   Use the smaller quotas (tightened_quotas).\n"
            "normal  Go back to the normal quotas.\n"
            "summaries-on-request\n"
            "        Write an AI summary only when a visitor asks for it.\n"
            "summaries-automatic\n"
            "        Write one for each search with good results.\n\n"
            "Set SITE_NAMESPACE and HELM_RELEASE. Kubectl uses KUBECONFIG.\n"
            "Set REFRESH_ROOT if the release has no storage.folder."
        ),
    )
    parser.add_argument(
        "action",
        choices=("close", "open", "limit", "normal", *SUMMARIES, *OLD),
        metavar="action",
    )
    action = parser.parse_args().action
    if action in OLD:
        action = OLD[action]
    for name in ("SITE_NAMESPACE", "HELM_RELEASE"):
        if not os.environ.get(name):
            parser.exit(1, f"Export {name} first.\n")
    try:
        change(
            os.environ["SITE_NAMESPACE"], os.environ["HELM_RELEASE"], action
        )
    except ReleaseError as error:
        parser.exit(1, f"{error}\n")
    except BlockingIOError:
        parser.exit(1, LOCKED + (AT_ONCE if action == "close" else ""))
    except (OSError, KeyError, TypeError, ValueError):
        parser.exit(1, UNCONFIRMED + "\n")
    return 0
