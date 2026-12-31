"""Install the site on this machine, or give an installed one new settings.

The settings file has everything that a site can choose. This command makes the
rest: passwords, certificates, volumes and the first catalog. If it stops, the
same command goes on from there. It never deletes a volume, a Secret or a
finished index.
"""

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from depositarai import private_io
from depositarai.catalog.embedding import CATALOG_MANIFEST
from depositarai.catalog.errors import CatalogError
from depositarai.conditions.found_facts import FOLDER
from depositarai.operations import refresh_policy
from depositarai.operations.deployment import page, site, storage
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
    STATE,
    RefreshStateError,
    read_record,
    require_current,
)
from depositarai.operations.deployment.release import (
    refresh_binding,
    settings,
)
from depositarai.operations.deployment.release.commands import (
    HELM_STATES,
    ReleaseError,
    Support,
    _require,
    _run,
    missing_tool,
    template_version,
)
from depositarai.operations.shared.source_identity import (
    require_clean_revision,
)
from depositarai.secrets import SERVICE_KEY, one_line
from depositarai.serialization import compact_json, strict_json
from depositarai.site import catalog_changes

from .namespace import (
    NAMESPACE,
    RELEASE,
    SCOPE,
    _claim,
    _disable_default_token,
    _get,
    _helm,
    _owner,
    _store,
)
from .recovery import (
    _check_models_here,
    _preflight,
    _replace_programs,
)

CHART = settings.CHART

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
    digest = values["identity"]["embeddingManifest"]
    refresh_binding.require_known_model(digest)
    # The programs of the night write there, and no other claim gets made.
    for name in ("catalogDownload", "foundFacts"):
        _require(
            values["inputs"][name] in ("", "cache"),
            f"inputs.{name} must be cache or empty",
        )
    data = Path(values["storage"]["folder"])
    try:
        # To lock the folder, an installation also reads those above it.
        rights = os.X_OK if preview else os.X_OK | os.R_OK
        models.require_open(*reversed(data.parents), data, rights=rights)
        _require_catalog_for_first_install(values, data)
        models.check_stores(data, values["models"], digest)
    except PermissionError:
        raise ValueError(
            f"Cannot open the site folder {data}. Check your permissions."
        ) from None
    refresh = values["refresh"]
    if refresh["enabled"]:
        reader.limits(refresh)
        if preview:
            nightly.warn_about_vectors(data)
    elif values["entry"]["proxy"]["enabled"]:
        _require(
            refresh.get("withdrawals") == "manual",
            "For entry.proxy.enabled, set refresh.enabled to true or "
            "refresh.withdrawals to manual.",
        )
    if values["inputs"]["foundFacts"]:
        _require(
            refresh["enabled"]
            and "answer" in models.on_card(values["models"]),
            "For inputs.foundFacts, set refresh.enabled to true, and let "
            "models.answer run on a card of this machine.",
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


def _require_catalog_for_first_install(
    values: Mapping[str, Any], folder: Path
):
    """Refuse what is seldom meant. A site that is there already can go on."""
    if (folder / "mark").exists():
        return
    _require(
        values.get("site"),
        "site is missing. Write the address and the name of your CKAN site.",
    )
    for field, paths in page.read_catalog(values).fields.items():
        _require(
            not re.search(r"\[\d*\]", str(paths)),
            f"site.fields.{field}: leave out numbers such as [0], because a "
            "path goes through each entry of a list",
        )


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


def _require_no_search_for_facts(answers: Path):
    """The program find-facts holds this lock while it works."""
    try:
        if answers.exists():
            with private_io.locked_directory(answers):
                pass
    except BlockingIOError:
        raise ReleaseError("find-facts works in this folder") from None


def install(file: Path, support: Support, *, rotate: str = ""):
    values, files, services, manifests, _ = check_site(file, preview=False)
    if models.ignores_summary(values["models"]):
        print(preview.IGNORED_SUMMARY)
    support.step = "install.prepare"
    settings.restart_with_site(values.get("site"))
    folder = Path(values["storage"]["folder"])
    refresh = values["refresh"]
    enabled = refresh["enabled"]
    timers = nightly.reserve_timers(folder) if enabled else nullcontext()
    with timers, private_io.locked_directory(folder) as lock:
        _require_no_search_for_facts(folder / "cache" / FOLDER)
        revision = require_clean_revision(inputs.ROOT)
        support.revision = revision
        # The site then has its catalog from the nightly refresh.
        has_refresh_journal = (folder / STATE).exists()
        manifest = values["identity"]["embeddingManifest"]
        _check_source(folder, lock if has_refresh_journal else None, manifest)
        node = _check_models_here(folder, manifests[-1])
        made, restart = _prepare(
            folder,
            values,
            files,
            services,
            has_refresh_journal,
            node,
            rotate,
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
        nightly.configure(folder, NAMESPACE, first, embedding, refresh)
        _warm(values["models"], support)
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
        "For a private site, set publicEntry.enabled to false. For visitors, "
        "set entry.proxy.precheck or entry.proxy.enabled to true.",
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
        (journal_fd is None or saved) and None not in sources,
        "Check refresh-settings.json before installing.",
    )
    changed = catalog_changes(expected, *sources)
    _require(
        not changed,
        f"site changed: {changed}. See update-the-site.md"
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
        refresh_binding.require_embedding(record, manifest, replaceable=True)


def _prepare(
    folder: Path,
    values: dict[str, Any],
    own: dict[str, Any],
    services: dict[str, Any],
    has_refresh_journal: bool,
    node: str,
    rotate: str,
):
    """Store the inputs and return the values for both releases.

    :param own: the files of the agents, which are one more input
    :return: the values and whether the programs must go
    """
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
    required = inputs.required_install_bytes(
        folder, values["models"], first=not last and not owner[2]
    )
    missing = required - shutil.disk_usage(folder).free
    _require(
        missing <= 0, f"Need {missing} bytes more for install. Make room."
    )
    # A lost connection can leave the model check in this namespace.
    _claim(folder, *owner)
    _disable_default_token()
    network.remove_interrupted_checks(SCOPE)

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
    if local := models.local(values["models"]):
        models.prepare(folder, local)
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
    return {
        "prepared": True,
        "identity": {
            "uid": os.getuid(),
            "gid": os.getgid(),
            "embeddingManifest": values["identity"]["embeddingManifest"],
        },
        "placement": {"nodeName": node},
        "refresh": {"slot": first, "firstSlot": first},
        "agents": {"services": services},
        "inputs": names | volumes,
    }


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
            "K3S_IMAGE_STORE": str(storage.reachable_image_store()),
            "SITE_FOLDER_LOCK_FD": str(lock),
        },
        # The folder stays locked until the release ends, also without us.
        pass_fds=(lock,),
    )
    _require(
        not ended.returncode, "the release failed. The lines above say why"
    )


def _warm(roles: Mapping[str, Mapping[str, Any]], support: Support):
    """Use the routed API, also after the refresh has replaced its Pod."""
    # This check wants the whole model on a card.
    warm = models.on_card(roles)
    if not warm:
        return
    support.step = "install.warm"
    print("Asking each language model a question on the GPU.", flush=True)
    args = (
        f"service/{API}",
        "--",
        "python",
        "-m",
        "depositarai.operations.shared.runtime_probe",
        *(f"--role={models.PROBES[role]}" for role in warm),
    )
    try:
        result = _run("kubectl", SCOPE, "exec", args, timeout=330)
    except ReleaseError:
        raise ReleaseError(
            "the new version runs, but a model failed the check above"
        ) from None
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
        # Without the names, Python also lacks its packages. So look first.
        if not shutil.which("helm"):
            raise missing_tool("helm")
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
        processor = platform.machine()
        _require(
            processor == "x86_64",
            f"The processor of this machine is {processor}, "
            "and the site needs x86_64.",
        )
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
