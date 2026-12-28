"""Claim a namespace for one site folder and store its objects."""

import json
import os
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.operations.deployment.refresh.record import FOLDER_LABEL
from depositarai.operations.deployment.release import settings
from depositarai.operations.deployment.release.commands import (
    ReleaseError,
    _require,
    _run,
)
from depositarai.serialization import compact_json, strict_json

from . import inputs

NAMESPACE = os.environ.get("SITE_NAMESPACE", "depositarai")
RELEASE = os.environ.get("HELM_RELEASE", "depositarai")
SCOPE = ("--namespace", NAMESPACE)
# Kubernetes puts these into each namespace.
EMPTY = {"configmap/kube-root-ca.crt", "serviceaccount/default"}


def _get(kind: str, *name: str) -> Any:
    text = settings.get(NAMESPACE, kind, *name, output="json")
    return strict_json(text) if text else None


def _owner(folder: Path, keys: set[str]):
    """Refuse a folder or a namespace that belongs to another site.

    :return: the label for both, whether the namespace has it, and the mark
    """
    for pattern in ("*", "*/*", "private/*/*", "dictionary/*/*"):
        for path in folder.glob(pattern):
            _require(not path.is_symlink(), f"{path} is a link")
    mark = folder / "mark"
    text = mark.read_text() if mark.exists() else ""
    rest = {path.name for path in folder.iterdir()} - {"models"}
    # A first run that was killed can leave such a file.
    rest = {n for n in rest if not private_io.RECORD_TEMP.fullmatch(n)}
    cluster = _get("namespace", "kube-system")["metadata"]["uid"]
    site = compact_json([str(folder), cluster, NAMESPACE, RELEASE])
    label = sha256(site).hexdigest()[:16]
    space = _get("namespace", NAMESPACE)
    found = space and space["metadata"].get("labels", {}).get(FOLDER_LABEL)
    _require(
        text in ("new", label) if text or found == label else not rest,
        f"{folder} must be empty, or made for this namespace and cluster",
    )
    ours = found == label if found else text == "new" or not _others(keys)
    _require(ours, f"the namespace {NAMESPACE} has things of others")
    return label, found, text


def _claim(folder: Path, label: str, found: str | None, text: str):
    """Let this folder and the namespace belong together."""
    if found and text == label:
        return
    mark = folder / "mark"
    # The word `new` stays until the namespace has the label.
    inputs.write(mark, text or label)
    if not found:
        namespace = {
            "metadata": {"name": NAMESPACE, "labels": {FOLDER_LABEL: label}}
        }
        namespace = {"apiVersion": "v1", "kind": "Namespace", **namespace}
        # Kubernetes refuses the second one of two folders with this conflict.
        _store(folder, {"namespace": namespace}, f"depositarai-{label}")
    inputs.write(mark, label)


def _disable_default_token():
    # Kubernetes owns this account and creates it after the namespace.
    account = _get("serviceaccount", "default")
    if account is None:
        _run(
            "kubectl",
            SCOPE,
            "wait",
            ("--for=create", "serviceaccount/default", "--timeout=30s"),
            timeout=60,
        )
    elif account.get("automountServiceAccountToken") is False:
        return
    _run(
        "kubectl",
        SCOPE,
        "patch",
        (
            "serviceaccount",
            "default",
            "--type=merge",
            "--patch",
            '{"automountServiceAccountToken":false}',
        ),
        timeout=60,
    )


def _others(keys: set[str]):
    """Name each object in the namespace, except for these Secrets."""
    which = ("--namespaced", "--verbs=list,create", "--output=name")
    kinds = _run("kubectl", SCOPE, "api-resources", which, timeout=60)
    kinds = [k for k in kinds.decode().split() if not k.startswith("events")]
    names = settings.get(NAMESPACE, ",".join(kinds), output="name")
    return set(names.decode().split()) - EMPTY - keys


def _store(
    folder: Path,
    objects: Mapping[str, Mapping[str, Any]],
    owner: str = "kubectl",
):
    """Send the objects to the cluster, and return their names."""
    file = folder / "private/objects.json"
    file.parent.mkdir(mode=0o700, exist_ok=True)
    how = ("--server-side", f"--field-manager={owner}", "-f", file)

    def apply(*rows: Mapping[str, Any], show: bool):
        listing = {"apiVersion": "v1", "kind": "List", "items": rows}
        inputs.write(file, json.dumps(listing))
        _run("kubectl", SCOPE, "apply", how, timeout=60, log_stderr=show)

    try:
        apply(*objects.values(), show=False)
    except ReleaseError:
        # Find the one that fails. The answer about a Secret can repeat it.
        for row in objects.values():
            kind, name = row["kind"], row["metadata"]["name"]
            try:
                apply(row, show=kind != "Secret")
            except ReleaseError:
                reason = f"Kubernetes didn't store the {kind} {name}"
                raise ValueError(reason) from None
    return {key: row["metadata"]["name"] for key, row in objects.items()}


def _helm(action: str, *words: str) -> Any:
    words = (*words, "--output", "json")
    return strict_json(_run("helm", SCOPE, action, words, timeout=60))
