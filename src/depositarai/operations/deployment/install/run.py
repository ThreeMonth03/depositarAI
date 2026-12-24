"""Install the site on this machine, or give an installed one new settings.

The settings file has everything that a site can choose. This command makes the
rest: passwords, certificates, volumes and the first catalog. If it stops, the
same command goes on from there. It never deletes a volume, a Secret or a
finished index.
"""

import argparse
import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from typing import Any

from depositarai import private_io
from depositarai.catalog.embedding import CATALOG_MANIFEST, MODEL_DIGEST
from depositarai.catalog.errors import CatalogError
from depositarai.operations.deployment.install import catalog, inputs
from depositarai.operations.deployment.refresh.record import API, SLOT
from depositarai.operations.deployment.release import settings
from depositarai.operations.deployment.release.commands import _require, _run
from depositarai.operations.metadata_sync.sync import known_failure_diagnostic
from depositarai.operations.shared.source_identity import (
    require_clean_revision,
)
from depositarai.serialization import compact_json, strict_json
from depositarai.site import read_site

CHART = inputs.ROOT / "deploy/k3s/chart"
NAMESPACE = os.environ.get("SITE_NAMESPACE", "depositarai")
RELEASE = os.environ.get("HELM_RELEASE", "depositarai")
SCOPE = ("--namespace", NAMESPACE)
LABEL = "depositarai-folder"
# Kubernetes puts these into each namespace.
EMPTY = {"configmap/kube-root-ca.crt", "serviceaccount/default"}
ERRORS = (OSError, ValueError, CatalogError, subprocess.SubprocessError)
WAY_IN = (
    f"kubectl --namespace {NAMESPACE} port-forward --address=127.0.0.1 "
    "deployment/web-nginx 18083:8080"
)


def install(file):
    values = settings.merged_values(
        NAMESPACE,
        ["-f", file],
        CHART / "values.yaml",
        CHART / "values.schema.json",
    )
    _use_site(values["site"] or "")
    folder, refresh = values["storage"]["folder"], values["refresh"]["root"]
    _require(folder, "storage.folder must name a folder of this machine")
    folder = Path(folder)
    with private_io.locked_directory(folder) as lock:
        made = _prepare(folder, values)
        manifest = made["identity"]["embeddingManifest"]
        if not refresh:
            _take_back()
            if not _get("service", API):
                _release(folder, {**made, "onlyIndex": True}, file, lock)
            revision = require_clean_revision(inputs.ROOT)
            record = catalog.download(folder, revision, manifest)
            catalog.build(folder, record, *_builders(manifest))
        record = catalog.read(folder, catalog.RECORD)
        _require(record, "install the site once without refresh.root")
        made["identity"]["bundle"] = record["bundle_id"]
        made["identity"]["manifest"] = record["manifest"]
        bundle = os.path.relpath(record["bundle_path"], folder / "catalog")
        made["storage"]["bundle"] = bundle
        made["inputs"] |= _store(folder, inputs.reader(folder, record))
        _release(folder, made, file, lock, refresh)
    print(f"The site runs. To open it, keep this running:\n  {WAY_IN}")
    print("Then go to http://127.0.0.1:18083 on this machine.")


def _use_site(site):
    site = site if isinstance(site, str) else compact_json(site).decode()
    if site != os.environ.get("DEPOSITAR_SITE", ""):
        if site:
            read_site(site.encode())
        # The modules read the site when they load, so this starts again.
        os.environ["DEPOSITAR_SITE"] = site
        os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])


def _get(kind, *name) -> Any:
    text = settings.get(NAMESPACE, kind, *name, output="json")
    return strict_json(text) if text else None


def _prepare(folder, values):
    """Check the cluster, store the inputs, and return the values."""
    nodes = _get("nodes")["items"]
    here = Path("/etc/machine-id").read_text().strip()
    _require(
        [row["status"]["nodeInfo"]["machineID"] for row in nodes] == [here],
        "the cluster must be this one machine, where the files are",
    )
    keys = {model.get("keySecret") for model in values["models"].values()}
    for name in filter(None, keys):
        settings.secret_key(NAMESPACE, name, "key")
    _claim(folder, {f"secret/{name}" for name in keys})
    inputs.make_files(folder)
    objects = inputs.objects(folder) | inputs.lists(NAMESPACE)
    volumes = {"modelCache": "models", "catalogBundle": "catalog"}
    volumes["catalogDictionary"] = "dictionary"
    manifest = values["identity"]["embeddingManifest"] or MODEL_DIGEST
    return {
        "prepared": True,
        "storage": {"className": ""},
        "identity": {
            "uid": os.getuid(),
            "gid": os.getgid(),
            "embeddingManifest": manifest,
        },
        "cutover": {
            "enabled": True,
            "gpuEnabled": True,
            "redisEnabled": True,
            "nodeName": nodes[0]["metadata"]["name"],
            "refreshSlot": "seed",
        },
        "inputs": inputs.LISTS | volumes | _store(folder, objects),
    }


def _claim(folder, keys):
    """Let this folder and the namespace belong together, or change nothing."""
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
    found = space and space["metadata"].get("labels", {}).get(LABEL)
    _require(
        text in ("new", label) if text or found == label else not rest,
        f"{folder} must be empty, or made for this namespace and cluster",
    )
    ours = found == label if found else text == "new" or not _others(keys)
    _require(ours, f"the namespace {NAMESPACE} has things of others")
    # The word `new` stays until the namespace has the label.
    inputs.write(mark, text or label)
    if not found:
        new = {"metadata": {"name": NAMESPACE, "labels": {LABEL: label}}}
        new = {"apiVersion": "v1", "kind": "Namespace", **new}
        # Kubernetes refuses the second one of two folders with this conflict.
        _store(folder, {"namespace": new}, f"depositarai-{label}")
    inputs.write(mark, label)


def _others(keys):
    """Name each object in the namespace, except for these Secrets."""
    which = ("--namespaced", "--verbs=list,create", "--output=name")
    kinds = _run("kubectl", SCOPE, "api-resources", which, timeout=60)
    kinds = [k for k in kinds.decode().split() if not k.startswith("events")]
    names = settings.get(NAMESPACE, ",".join(kinds), output="name")
    return set(names.decode().split()) - EMPTY - keys


def _store(folder, objects, owner="kubectl"):
    """Send the objects to the cluster, and return their names."""
    file = folder / "private/objects.json"
    file.parent.mkdir(mode=0o700, exist_ok=True)
    rows = {"apiVersion": "v1", "kind": "List", "items": [*objects.values()]}
    inputs.write(file, json.dumps(rows))
    how = ("--server-side", f"--field-manager={owner}", "-f", file)
    _run("kubectl", SCOPE, "apply", how, timeout=60)
    return {key: row["metadata"]["name"] for key, row in objects.items()}


def _helm(action, *words) -> Any:
    words = (*words, "--output", "json")
    return strict_json(_run("helm", SCOPE, action, words, timeout=60))


def _take_back():
    """Undo a release that broke off, because Helm refuses the next one."""
    api = _get("service", API)
    moved = api and api["spec"]["selector"].get(SLOT) != "seed"
    _require(not moved, "the nightly refresh is on, so set refresh.root")
    last = _helm("list", "--all", "--filter", f"^{RELEASE}$")
    if last and last[0]["status"] != "deployed":
        done = [
            str(row["revision"])
            for row in _helm("history", RELEASE)
            if row["status"] in ("deployed", "superseded")
        ]
        action = "rollback" if done else "uninstall"
        _run("helm", SCOPE, action, (RELEASE, *done[-1:]), timeout=300)


def _release(folder, made, file, lock, refresh=""):
    """Release this commit with these values, and then the settings file."""
    values = folder / "values.json"
    inputs.write(values, json.dumps(made))
    script = ["bash", "scripts/operations/k3s-release.sh", "--only-given"]
    subprocess.run(
        [*script, RELEASE, NAMESPACE, refresh, "-f", values, "-f", file],
        cwd=inputs.ROOT,
        check=True,
        env={"K3S_IMAGE_STORE": "/var/lib/rancher/k3s", **os.environ},
        # The folder stays locked until the release ends, also without us.
        pass_fds=(lock,),
    )


def _builders(manifest):
    """Return the addresses, the model and the present catalog of the site."""
    services = ("opensearch-search", "filtered-embedding")
    peers = [_get("service", name)["spec"]["clusterIP"] for name in services]
    template = _get("deployment", services[1])["spec"]["template"]
    [container] = template["spec"]["containers"]
    environment = {row["name"]: row["value"] for row in container["env"]}
    model = {"image": container["image"], "environment": environment}
    model = {"services": {"ollama-embedding": model}}
    searched = _helm("get", "values", RELEASE)["identity"].get("bundle")
    return peers, {CATALOG_MANIFEST: manifest, **model}, searched


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("settings", type=Path, help="the settings of the site")
    file = parser.parse_args().settings.resolve()
    # The Pods run as this user, and nobody else needs the files.
    os.umask(0o077)
    try:
        _require(os.getuid(), "start this as yourself, not as root")
        os.environ.setdefault("KUBECONFIG", str(Path.home() / ".kube/config"))
        install(file)
    except BlockingIOError:
        parser.exit(1, "Another install works in this folder.\n")
    except KeyboardInterrupt:
        parser.exit(130, "\nThe same command goes on from here.\n")
    except ERRORS as e:
        reason = known_failure_diagnostic(e).get("error_description", e)
        parser.exit(1, f"The installation stopped: {reason}\n")
