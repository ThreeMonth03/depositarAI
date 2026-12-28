"""Install the site on this machine, or give an installed one new settings.

The settings file has everything that a site can choose. This command makes the
rest: passwords, certificates, volumes and the first catalog. If it stops, the
same command goes on from there. It never deletes a volume, a Secret or a
finished index.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from depositarai import private_io
from depositarai.catalog.embedding import CATALOG_MANIFEST, MODEL_DIGEST
from depositarai.catalog.errors import CatalogError
from depositarai.operations import refresh_policy
from depositarai.operations.deployment import site
from depositarai.operations.deployment.install import (
    agents,
    catalog,
    inputs,
    models,
    network,
    nightly,
    preview,
)
from depositarai.operations.deployment.refresh import reader
from depositarai.operations.deployment.refresh.record import (
    API,
    FOLDER_LABEL,
    SLOT,
    STATE,
    RefreshStateError,
    first_state,
    read_record,
    require_current,
)
from depositarai.operations.deployment.release import refresh_binding, settings
from depositarai.operations.deployment.release.commands import (
    HELM_STATES,
    ReleaseError,
    Support,
    _require,
    _run,
    template_version,
)
from depositarai.operations.deployment.release.slot import stored_slot
from depositarai.operations.shared.source_identity import (
    require_clean_revision,
)
from depositarai.secrets import SERVICE_KEY, one_line
from depositarai.serialization import compact_json, strict_json
from depositarai.site import catalog_source

CHART = settings.CHART
NAMESPACE = os.environ.get("SITE_NAMESPACE", "depositarai")
RELEASE = os.environ.get("HELM_RELEASE", "depositarai")
SCOPE = ("--namespace", NAMESPACE)
# Kubernetes puts these into each namespace.
EMPTY = {"configmap/kube-root-ca.crt", "serviceaccount/default"}
ERRORS = (OSError, ValueError, CatalogError, subprocess.SubprocessError)
EXPLAINED = "docs/guide/operations/messages.md says what to do."
WAY_IN = " ".join(
    (
        "kubectl",
        "--namespace",
        NAMESPACE,
        "port-forward",
        "--address=127.0.0.1",
        "deployment/web-nginx",
        "18083:8080",
    )
)


def check_site(file: Path, *, preview: bool):
    """Check the index and full site before taking a lock or calling out."""
    _require(
        NAMESPACE != "default",
        "the site needs a namespace of its own, and not default",
    )
    values = settings.site_overrides(NAMESPACE, ["-f", file], install=True)
    _require(
        values["storage"]["folder"],
        "storage.folder must name a folder of this machine",
    )
    # The refresh writes the file there, and no other claim gets made.
    _require(
        values["inputs"]["catalogDownload"] in ("", "cache"),
        "inputs.catalogDownload must be cache or empty",
    )
    refresh = values["refresh"]
    if refresh["enabled"]:
        reader.limits(refresh)
    elif values["entry"]["proxy"]["enabled"]:
        _require(
            refresh.get("withdrawals") == "manual",
            "For entry.proxy.enabled, set refresh.enabled to true or "
            "refresh.withdrawals to manual.",
        )
    folder = values["agents"]["folder"]
    if preview:
        agents.warn_about_names(file.parent)
        if folder and Path(folder) != file.parent:
            agents.warn_about_names(Path(folder))
    files, services, overrides = agents.read(
        folder, literal=not values["models"].get("answer"), quiet=preview
    )
    made = _example(values, files, services)
    manifests = _render_index_and_site(values, made)
    return values, files, services, manifests, overrides


# The keys that --rotate can change, with the input of the chart for each
ROTATIONS = {
    "api_key": "queryCredentials",
    "session_redis_password": "sessionsCredentials",
    "native-gateway": "gatewayTLS",
    **dict.fromkeys(inputs.SECRETS["entryCredentials"], "entryCredentials"),
    **dict.fromkeys(
        ("public-edge", "public-entry", "public-edge-hop"), "entryTLS"
    ),
}


def _rotation_name(name: str):
    if name not in ROTATIONS:
        raise argparse.ArgumentTypeError(
            "Choose one of " + ", ".join(ROTATIONS)
        )
    return name


def _check_rotation(
    folder: Path, name: str, values: Mapping[str, Any], refreshed: bool
):
    """Refuse a key that install didn't make, or can't change alone."""
    active = _helm("get", "values", RELEASE, "--all")
    key = ROTATIONS[name]
    file = inputs.key_file(folder / "private", name)
    if key in ("entryCredentials", "entryTLS"):
        _require(
            all(v["publicEntry"]["enabled"] for v in (values, active)),
            "The site needs the public entry for this key.",
        )
    if name == "api_key":
        _require(
            not refreshed
            and not values["refresh"]["enabled"]
            and not active["refresh"]["enabled"],
            "The nightly refresh needs the same API key.",
        )
    ref = active["inputs"].get(key)
    secret = ref and _get("secret", ref)
    _require(
        secret
        and secret.get("immutable")
        and settings.stored(key.lower(), secret["data"])["metadata"]["name"]
        == ref
        and file.name in secret["data"]
        and file.exists(),
        "Choose a key made by install for this site.",
    )


def install(file: Path, support: Support, *, rotate: str = ""):
    values, files, services, _, _ = check_site(file, preview=False)
    if models.ignores_summary(values["models"]):
        print(preview.IGNORED_SUMMARY)
    support.step = "install.prepare"
    _use_site(values.get("site") or "")
    folder = Path(values["storage"]["folder"])
    refresh = values["refresh"]
    enabled = refresh["enabled"]
    timers = nightly.reserve_timers(folder) if enabled else nullcontext()
    with timers, private_io.locked_directory(folder) as lock:
        revision = require_clean_revision(inputs.ROOT)
        support.revision = revision
        # The site then has its catalog from the nightly refresh.
        has_refresh_journal = (folder / STATE).exists()
        manifest = values["identity"]["embeddingManifest"] or MODEL_DIGEST
        _check_source(folder, lock if has_refresh_journal else None, manifest)
        made, restart = _prepare(
            folder, values, files, services, has_refresh_journal, rotate
        )
        support.step = "install.catalog"
        if has_refresh_journal:
            record = catalog.read(folder, nightly.SETTINGS)["seed"]
        else:
            support.step = "install.release"
            if restart:
                # The site runs on if the next one can't start. The names of
                # the catalog don't matter for this.
                names = {"queryBinding": "any", "queryCredentials": "any"}
                whole = _whole(made, "0" * 64, "0" * 64, "any", names)
                _release(folder, whole, file, lock, only_check=True)
                print("Removing the programs, to start them anew.")
                print("The data stays.", flush=True)
                _run(
                    "helm",
                    SCOPE,
                    timeout=300,
                    action="uninstall",
                    args=(RELEASE,),
                )
            if not _get("service", API):
                _release(folder, {**made, "onlyIndex": True}, file, lock)
            support.step = "install.catalog"
            record = catalog.download(folder, revision, manifest)
            catalog.build(folder, record, *_builders(manifest))
        path = os.path.relpath(record["bundle_path"], folder / "catalog")
        names = _store(folder, inputs.reader(folder, record))
        whole = _whole(
            made, record["bundle_id"], record["manifest"], path, names
        )
        support.step = "install.release"
        _release(
            folder,
            whole,
            file,
            lock,
            str(folder) if has_refresh_journal else "",
        )
        support.step = "install.refresh"
        first = {
            **record,
            "revision": revision,
            "slot": made["refresh"]["firstSlot"],
        }
        embedding = _builders(manifest)[1] if enabled else None
        nightly.configure(
            folder, NAMESPACE, first, embedding, refresh["files"]
        )
        if models.local_answer(values["models"]):
            support.step = "install.warm"
            _warm_answer()
    site.installed(SCOPE)
    print(f"To open it, keep this running:\n  {WAY_IN}")
    print("Then go to http://127.0.0.1:18083 on this machine.")
    if rotate:
        print(f"The site now uses the new {rotate}.")


def _key_names(
    roles: Mapping[str, Mapping[str, Any]],
    services: Mapping[str, Mapping[str, Any]],
) -> set[str]:
    return {
        name
        for service in (*roles.values(), *services.values())
        if (name := service.get("keySecret"))
    }


def _example(
    values: dict[str, Any],
    files: Mapping[str, Any],
    services: dict[str, Any],
):
    """Stand in for published images and objects that have no names yet."""
    digest = "0" * 64
    names: dict[str, Any] = dict.fromkeys(
        (*inputs.SECRETS, "catalogSettings"), "example"
    )
    names.update(inputs.LISTS)
    if files:
        names["agents"] = "example"
    names.update(gatewaySettings="gateway", sessionsSettings="sessions")
    keys = _key_names(models.active(values["models"]), services)
    if keys:
        names["serviceKeys"] = dict.fromkeys(keys, f"servicekey-{digest}")
    made = _made(values, names, services, "example")
    schema = strict_json((CHART / "values.schema.json").read_bytes())
    images = schema["properties"]["images"]["properties"]
    made["images"] = {
        name: f"{name}@sha256:{digest}"
        for name, field in images.items()
        if field.get("x-owner") == "release"
    }
    made["sourceRevision"] = "0" * 40
    listener = settings._uses_listener(values["entry"]["proxy"])
    _require(
        listener or not values["publicEntry"]["enabled"],
        "For publicEntry.enabled, set entry.proxy.precheck or "
        "entry.proxy.enabled to true.",
    )
    if listener:
        names = made["inputs"]
        names["entrySettings"] = "entry-settings"
        # The install check needs a listener ConfigMap name before release.
        made["entry"] = {"proxy": {"settings": "office-settings"}}
        if values["countryCollector"]["release"]:
            made["countryCollector"] = {"entrySettings": "entry-settings"}
        settings.require_listener(values | {"inputs": names})
        settings.validate_entry_policy(values.get("entryPolicy", {}))
    return made


def _final(made: dict[str, Any]):
    digest = "0" * 64
    names = {"queryBinding": "binding", "queryCredentials": "credentials"}
    return _whole(made, digest, digest, f"bundles/{digest}", names)


def _render_index_and_site(values: dict[str, Any], made: dict[str, Any]):
    """Render the index and embedding model, then the full site."""
    final = _final(made)
    manifests = []
    errors = []
    diagnostics = StringIO()
    for settings_for_step in (made | {"onlyIndex": True}, final):
        try:
            with redirect_stderr(diagnostics):
                manifests.append(_render(values, settings_for_step))
        except ReleaseError as error:
            errors.append(str(error))
    if errors:
        for line in dict.fromkeys(diagnostics.getvalue().splitlines()):
            print(line, file=sys.stderr)
        raise ReleaseError("\n".join(dict.fromkeys(errors)))
    return manifests


def _render(values: dict[str, Any], made: dict[str, Any]):
    from depositarai.operations.shared import kubernetes_yaml

    # Helm has removed the key. Preserve the explicit null across the
    # second merge, which would otherwise restore the chart's answer model.
    if "answer" not in values["models"]:
        values = {**values, "models": {**values["models"], "answer": None}}
    with NamedTemporaryFile() as site, NamedTemporaryFile() as generated:
        site.write(compact_json(values))
        site.flush()
        generated.write(compact_json(made))
        generated.flush()
        options = (*template_version(), "-f", site.name, "-f", generated.name)
        manifest = _run(
            "helm", SCOPE, "template", (RELEASE, CHART, *options), timeout=60
        )
    return list(kubernetes_yaml.objects(manifest))


def _whole(
    made: dict[str, Any],
    bundle: str,
    manifest: str,
    path: str,
    names: Mapping[str, str],
):
    """Add a catalog and the names of its inputs to the values."""
    catalog = {"bundle": bundle, "manifest": manifest}
    return made | {
        "identity": made["identity"] | catalog,
        "storage": {"bundle": path},
        "inputs": made["inputs"] | names,
    }


def _check_source(folder: Path, journal_fd: int | None, manifest: str):
    """Keep the hourly check on the same source as the serving catalog."""
    saved = catalog.read(folder, nightly.SETTINGS)
    record = catalog.read(folder, catalog.RECORD)
    expected = os.environ.get("DEPOSITAR_SITE", "")
    sources = []
    if saved and (journal_fd is not None or record):
        sources.append(saved.get("environment", {}).get("DEPOSITAR_SITE"))
    if record and "site" in record:
        sources.append(record["site"])
    _require(
        journal_fd is None or saved,
        "Check refresh-settings.json before installing.",
    )
    _require(
        all(
            source is not None and catalog_source(source) == expected
            for source in sources
        ),
        "site changed. See update-the-site.md"
        "#make-the-catalog-anew before installing.",
    )

    if journal_fd is not None:
        state = read_record(journal_fd)
        active = refresh_binding.active_record(state)
        service = _get("service", API)
        if not service:
            raise RefreshStateError("k3s_refresh_journal_mismatch")
        require_current(state, service)
        refresh_binding.require_embedding(active, manifest)
    elif record:
        refresh_binding.require_embedding(record, manifest)


def _use_site(site: str | Mapping[str, Any]):
    site = catalog_source(site)
    if site != os.environ.get("DEPOSITAR_SITE", ""):
        # The modules read the site when they load, so this starts again.
        os.environ["DEPOSITAR_SITE"] = site
        os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])


def _get(kind: str, *name: str) -> Any:
    text = settings.get(NAMESPACE, kind, *name, output="json")
    return strict_json(text) if text else None


def _prepare(
    folder: Path,
    values: dict[str, Any],
    own: dict[str, Any],
    services: dict[str, Any],
    has_refresh_journal: bool,
    rotate: str,
):
    """Check the cluster, store the inputs, and return the values.

    :param own: the files of the agents, which are one more input
    :return: the values and whether the programs must go
    """
    nodes = _get("nodes")["items"]
    here = Path("/etc/machine-id").read_text().strip()
    _require(
        [row["status"]["nodeInfo"]["machineID"] for row in nodes] == [here],
        "the cluster must be this one machine, where the files are",
    )
    roles = models.active(values["models"])
    keys = {name: _read_key(name) for name in _key_names(roles, services)}
    # A declared key may already be there even when its model is off.
    declared = _key_names(values["models"], services)
    owner = _owner(folder, {f"secret/{name}" for name in declared})
    last = _helm("list", *HELM_STATES, "--filter", f"^{RELEASE}$")
    if rotate:
        label, found, mark = owner
        _require(
            label == found == mark
            and last
            and last[0]["status"] == "deployed",
            "Run install without --rotate first.",
        )
        _check_rotation(folder, rotate, values, has_refresh_journal)
    if not last and not owner[2]:
        required = inputs.required_install_bytes(folder, values["models"])
        missing = required - shutil.disk_usage(folder).free
        _require(
            missing <= 0,
            f"Need {missing} bytes more for install. Make room.",
        )
    # A lost connection can leave the model check in this namespace.
    _claim(folder, *owner)
    _disable_default_token()
    network.remove_interrupted_checks(SCOPE)
    node = nodes[0]["metadata"]["name"]

    def probe_rows():
        made = _example(values, own, services)
        made["placement"]["nodeName"] = node
        return _render(values, _final(made))

    installed, versions = _preflight(
        folder, roles, keys, last, has_refresh_journal, probe_rows
    )
    lists, missing = inputs.lists(NAMESPACE, installed)
    if rotate:
        inputs.replace_key(folder / "private", rotate)
    inputs.make_files(folder)
    if models.local_answer(values["models"]):
        models.prepare_answer(folder)
    objects = inputs.objects(folder) | missing | own
    names = _store_inputs(
        folder, objects, versions or inputs.service_keys(folder, keys)
    )
    names.update(lists)
    first = "first"
    if installed:
        refresh = installed.get("refresh", {})
        first = refresh.get("firstSlot") or "seed"
    made = _made(values, names, services, node, first)
    # The first chart used its name as the Pod label. Keep the selectors.
    made["nameOverride"] = (
        installed.get("nameOverride", "depositarai-shadow")
        if installed
        else ""
    )
    restart = bool(last) and (
        not installed or _replace_programs(folder, has_refresh_journal)
    )
    return made, restart


def _made(
    values: Mapping[str, Any],
    names: dict[str, Any],
    services: dict[str, Any],
    node: str,
    first: str = "first",
) -> dict[str, Any]:
    volumes = {"modelCache": "models", "catalogBundle": "catalog"}
    volumes["catalogDictionary"] = "dictionary"
    manifest = values["identity"]["embeddingManifest"] or MODEL_DIGEST
    return {
        "prepared": True,
        "identity": {
            "uid": os.getuid(),
            "gid": os.getgid(),
            "embeddingManifest": manifest,
        },
        "placement": {"nodeName": node},
        "refresh": {"slot": first, "firstSlot": first},
        "agents": {"services": services},
        "inputs": names | volumes,
    }


def _preflight(
    folder: Path,
    roles: Mapping[str, Mapping[str, Any]],
    keys: Mapping[str, str],
    last: Sequence[Mapping[str, Any]],
    has_refresh_journal: bool,
    probe_rows: Callable[[], Sequence[Mapping[str, Any]]],
):
    """Test the keys before changing the site, even during recovery."""
    deployed, rollback = _recovery(last, has_refresh_journal)
    installed = {}
    if deployed:
        target = ("--revision", rollback) if rollback else ()
        installed = _helm("get", "values", RELEASE, *target, "--all")
    versions = inputs.service_keys(folder, keys)
    _check_models(roles, keys, versions, installed, probe_rows)
    if rollback:
        _run("helm", SCOPE, "rollback", (RELEASE, rollback), timeout=300)
    return installed, versions


def _check_models(
    roles: Mapping[str, Mapping[str, Any]],
    keys: Mapping[str, str],
    versions: Mapping[str, Any],
    installed: Mapping[str, Any],
    probe_rows: Callable[[], Sequence[Mapping[str, Any]]],
):
    """Ask only the changed services, so a renewal can run during an outage."""
    previous = installed.get("inputs", {}).get("serviceKeys", {})
    changed = {
        name
        for name in keys
        if name not in versions
        or versions[name]["metadata"]["name"] != previous.get(name)
    }
    if not roles.get("answer"):
        return
    installed_roles = models.active(installed.get("models", {}))
    selected = {
        role: model
        for role, model in roles.items()
        if model != installed_roles.get(role)
        or model.get("keySecret") in changed
    }
    if any(model.get("api") == "openai" for model in selected.values()):
        with network.probe(SCOPE, probe_rows()) as pod:
            models.check(selected, keys, pod)


def _store_inputs(
    folder: Path, objects: dict[str, Any], versions: Mapping[str, Any]
):
    """Store the checked keys once, even if multiple services share one."""
    references = {
        name: row["metadata"]["name"] for name, row in versions.items()
    }
    copies = {references[name]: row for name, row in versions.items()}
    stored = _store(folder, objects | copies)
    names: dict[str, Any] = {k: stored[k] for k in objects}
    if references:
        names["serviceKeys"] = references
    return names


def _read_key(name: str):
    """Return the key, or refuse one that the search API can't read later."""
    key = settings.secret_key(NAMESPACE, name, "key", service=True)
    try:
        return one_line(key, SERVICE_KEY)
    except ValueError:
        words = "the key in the Secret named by keySecret isn't one word"
        raise ValueError(words) from None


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


def _recovery(last: Sequence[Mapping[str, Any]], has_refresh_journal: bool):
    """Find a good release and any rollback to do after the model tests."""
    api = _get("service", API)
    slot = api and api["spec"].get("selector", {}).get(SLOT)
    if not has_refresh_journal and api:
        # The installer has yet to read the catalog. Check the route now.
        first_state({"slot": slot}, api)
    if last and last[0]["status"] == "deployed":
        return True, ""
    history = _helm("history", RELEASE) if last else []
    good = [
        int(row["revision"])
        for row in history
        if row["status"] in ("deployed", "superseded")
    ]
    if not good:
        _require(
            not has_refresh_journal,
            "no good Helm revision for the refreshed site",
        )
        return False, ""

    revision = str(max(good))
    if has_refresh_journal:
        target = _helm("get", "values", RELEASE, "--revision", revision)
        if slot != stored_slot(target):
            # A release first tells Helm the slot of the last refresh. If that
            # broke off, the next release goes on with it.
            return True, ""
    return True, revision


def _replace_programs(folder: Path, has_refresh_journal: bool):
    """Check the certificate of the index after any rollback."""
    # Kubernetes never replaces the index while nobody trusts it.
    ca, ended = _index_certificate()
    if has_refresh_journal:
        _require(not ended, "the certificate of the index has ended")
        return False
    return ended or ca != (folder / "private" / inputs.INDEX_CA).read_bytes()


def _index_certificate():
    """Return the CA of the index, and whether its certificate has ended."""
    name = _helm("get", "values", RELEASE)["inputs"]["catalogTLS"]
    files = [Path(path).name for path in inputs.SECRETS["catalogTLS"][:2]]
    ca, node = (settings.secret_key(NAMESPACE, name, key) for key in files)
    return ca, inputs.ends(node)


def _release(
    folder: Path,
    made: Mapping[str, Any],
    file: Path,
    lock: int,
    refresh: str = "",
    *,
    only_check: bool = False,
):
    """Release this commit with these values, and then the settings file.

    :param only_check: download the images, and change nothing in the site
    """
    values = folder / "values.json"
    inputs.write(values, json.dumps(made))
    script = ["bash", "scripts/operations/k3s-release.sh"]
    script += ["--pull-only"] * only_check + ["--only-given"]
    ended = subprocess.run(
        [*script, RELEASE, NAMESPACE, refresh, "-f", values, "-f", file],
        cwd=inputs.ROOT,
        check=False,
        env={
            **os.environ,
            "K3S_IMAGE_STORE": inputs.image_store(),
            "SITE_FOLDER_LOCK_FD": str(lock),
        },
        # The folder stays locked until the release ends, also without us.
        pass_fds=(lock,),
    )
    _require(
        not ended.returncode, "the release failed. The lines above say why"
    )


def _warm_answer():
    """Use the routed API, also after the refresh has replaced its Pod."""
    print("Asking the answer model a question on the GPU.", flush=True)
    args = (
        f"service/{API}",
        "--",
        "python",
        "-m",
        "depositarai.operations.shared.runtime_probe",
        "--answer-only",
    )
    result = _run("kubectl", SCOPE, "exec", args, timeout=330)
    print(result.decode().strip())


def _builders(manifest: str):
    """Return the addresses, the model and the present catalog of the site."""
    embedding = "filtered-embedding"
    peers = (
        _get("service", "opensearch-search")["spec"]["clusterIP"],
        _get("service", embedding)["spec"]["clusterIP"],
    )
    template = _get("deployment", embedding)["spec"]["template"]
    [container] = template["spec"]["containers"]
    environment = {row["name"]: row["value"] for row in container["env"]}
    model = {"image": container["image"], "environment": environment}
    model = {"services": {"ollama-embedding": model}}
    installed_bundle_id = _helm("get", "values", RELEASE)["identity"].get(
        "bundle"
    )
    return peers, {CATALOG_MANIFEST: manifest, **model}, installed_bundle_id


def main():
    parser = argparse.ArgumentParser(
        description="Install or update a site on this machine.",
        epilog=(
            "Environment: SITE_NAMESPACE, HELM_RELEASE, KUBECONFIG, "
            "DEPOSITAR_SITE, K3S_IMAGE_STORE."
        ),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--rotate",
        type=_rotation_name,
        action="append",
        metavar="NAME",
        help="also make a new key, one of " + ", ".join(ROTATIONS),
    )
    mode.add_argument(
        "--check",
        action="store_true",
        help="check the settings and say what they do, install nothing",
    )
    parser.add_argument(
        "settings", type=Path, help="site.yaml, with --check also its folder"
    )
    support = Support("install.settings")
    try:
        _run_install(parser, support)
    except SystemExit as stopped:
        if stopped.code and "--check" not in sys.argv:
            site.show_health({}, step=support.step, stream=sys.stderr)
            support.report(int(stopped.code))
        raise


def _run_install(parser: argparse.ArgumentParser, support: Support):
    options = parser.parse_args()
    rotate, *others = options.rotate or [""]
    if others:
        parser.error("change one key at a time")
    file = options.settings.resolve()
    if options.check and file.is_dir():
        file /= "site.yaml"
    try:
        if not shutil.which("helm"):
            print(
                "Get Helm with bash scripts/operations/k3s-release-tools.sh "
                "TOOLS_DIR.",
                file=sys.stderr,
            )
            raise ReleaseError("helm template failed")
        if options.check:
            with redirect_stdout(sys.stderr):
                values, _, _, rows, overrides = check_site(file, preview=True)
                paragraph = preview.describe(
                    rows[-1],
                    values=values,
                    overrides=overrides,
                    ignored_summary=models.ignores_summary(values["models"]),
                )
            print(paragraph)
            return
        # The Pods run as this user, and nobody else needs the files.
        os.umask(0o077)
        _require(os.getuid(), "start this as yourself, not as root")
        os.environ.setdefault("KUBECONFIG", str(Path.home() / ".kube/config"))
        install(file, support, rotate=rotate)
    except BlockingIOError:
        parser.exit(
            1,
            "Another install or the nightly refresh works in this folder.\n",
        )
    except KeyboardInterrupt:
        # With --rotate, the same command would make one more key.
        next_run = "Install without --rotate" if rotate else "The same command"
        parser.exit(130, f"\n{next_run} goes on from here.\n")
    except ERRORS as e:
        if options.check:
            print(e, file=sys.stderr)
            parser.exit(1)
        detail = str(e)
        if isinstance(e, RefreshStateError):
            advice = refresh_policy.next_step({"error_code": detail})
            detail = f"{detail}. {advice['next_step']}"
        parser.exit(1, f"The installation stopped: {detail}\n{EXPLAINED}\n")
