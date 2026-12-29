"""Show what a release changes, and store the settings of the site's entry.

  settings [--pull-only] NAMESPACE FOLDER [HELM_OPTION...]
  settings --check-site NAMESPACE [HELM_OPTION...]

The release script puts the installed values and the images of its commit into
the folder. This program compares the images, renders the settings from the
commit, and writes the Helm values that name them into the same folder. With
--pull-only, it stores nothing in the cluster.

An object is named after a hash of its content. So settings that stay the same
keep their name, and each Helm revision names the settings that it ran with.
"""

from __future__ import annotations

import hmac
import json
import os
import re
import shutil
import sys
from base64 import b64decode, b64encode
from collections.abc import Iterator, Mapping, Sequence
from contextlib import nullcontext
from difflib import unified_diff
from functools import partial
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Any

from depositarai.operations.deployment import (
    entry_settings,
    gateway_config,
    page,
    proxy_tls_config,
    site_yaml,
)
from depositarai.operations.deployment.public_entry.profile import (
    PublicEntryError,
    validate_entry_policy,
)
from depositarai.operations.deployment.refresh.record import (
    FIRST_SLOTS,
    as_owner,
)
from depositarai.operations.deployment.refresh.timing import start_time
from depositarai.operations.deployment.release import (
    commands,
    helm_errors,
    refresh_binding,
)
from depositarai.operations.deployment.release.commands import (
    ReleaseError,
    _require,
    get,
)
from depositarai.operations.deployment.release.retired_settings import migrate
from depositarai.operations.shared.paths import repository_root
from depositarai.serialization import canonical_json, strict_json
from depositarai.site import SiteError, catalog_changes, site_settings

CHART = repository_root() / "deploy/k3s/chart"

# The value of `inputs` that names each object.
INPUTS = {
    "entry-settings": "entrySettings",
    "gateway-settings": "gatewaySettings",
    "sessions-settings": "sessionsSettings",
}
# ConfigMap for the nginx listener that receives the front proxy requests.
LISTENER_SETTINGS = "office-origin-settings"


def front_machine_address(value: str):
    if type(value) is not str or not value.endswith("/32"):
        raise ValueError("vm_address_invalid")
    return proxy_tls_config.ipv4(value.removesuffix("/32"))


# How to read each setting of the listener, and what it must look like.
FORMS = {
    "entry.origin": (
        proxy_tls_config.public_authority,
        "https:// and the name of the site in small letters, without a slash "
        "at the end, such as https://search.example.org",
    ),
    "entry.proxy.frontMachineCIDR": (
        front_machine_address,
        "one IPv4 address with /32, such as 192.0.2.7/32",
    ),
    "entry.proxy.clientFingerprints": (
        proxy_tls_config.client_fingerprints,
        "a list of one or two different SHA-256 values, each with 64 digits "
        "0-9 and a-f and without colons",
    ),
}


def secret_key(namespace: str, name: str, key: str, *, service: bool = False):
    """Read only this key, because others can be private keys."""
    path = "jsonpath={.data." + key.replace(".", r"\.") + "}"
    value = get(namespace, "secret", name, output=path)
    label = "named by keySecret" if service else name
    _require(value, f"the Secret {label} has no {key}")
    return b64decode(value)


def _values_files(options: Sequence[str | Path]) -> Iterator[str]:
    words = iter(map(str, options))
    for word in words:
        if word in ("-f", "--values"):
            files = next(words, "")
        elif word.startswith(("--values=", "-f=")):
            files = word.partition("=")[2]
        elif word.startswith("-f"):
            files = word[2:]
        else:
            continue
        yield from files.split(",")


def _check_files(
    options: Sequence[str | Path], locations: dict[str, str] | None
):
    """Check each local values file separately, before Helm combines them."""
    for file in _values_files(options):
        if file and file != "-" and "://" not in file:
            try:
                site_yaml.checked_yaml(Path(file), locations=locations)
            except site_yaml.SiteYamlError as error:
                raise ReleaseError(str(error)) from None


def merged_values(
    namespace: str,
    options: Sequence[str | Path],
    *files: Path,
    locations: dict[str, str] | None = None,
):
    """Let Helm merge the options, with a chart that prints its values.

    :param files: the values and schema of a chart, to use them
    """
    _check_files(options, locations if not files else None)
    with TemporaryDirectory() as folder:
        template = Path(folder, "templates/values.yaml")
        template.parent.mkdir()
        for file in files:
            shutil.copy(file, folder)
        chart = {"apiVersion": "v2", "name": "options", "version": "0.0.0"}
        Path(folder, "Chart.yaml").write_text(json.dumps(chart))
        template.write_text("{{ toJson .Values }}")
        scope, arguments = ("--namespace", namespace), ("options", folder)
        text = commands._run(
            "helm",
            scope,
            "template",
            (*arguments, *options),
            timeout=60,
            log_stderr=partial(helm_errors.explain, locations=locations),
        )
    return strict_json(text.splitlines()[-1])


def _reserved_paths(
    given: Mapping[str, Any],
    schema: Mapping[str, Any],
    owners: set[str],
    prefix: str = "",
):
    """Use only chart names in the error. A value may be a password."""
    for name, field in schema.get("properties", {}).items():
        if name not in given or not field:
            continue
        path = prefix + name
        value = given[name]
        if field.get("x-owner") in owners and not (
            field.get("properties") and isinstance(value, dict) and value
        ):
            yield path
        elif isinstance(value, dict):
            yield from _reserved_paths(value, field, owners, path + ".")
        elif any(
            child.get("x-owner") in owners
            for child in field.get("properties", {}).values()
            if child
        ):
            # A blank table would erase the generated names below it.
            yield path


def _proxy(values: Mapping[str, Any]) -> Mapping[str, Any]:
    entry = values.get("entry")
    proxy = entry.get("proxy") if isinstance(entry, dict) else None
    return proxy if isinstance(proxy, dict) else {}


def _uses_listener(proxy: Mapping[str, Any]):
    return proxy.get("enabled") or proxy.get("precheck")


def _check_switches(
    given: Mapping[str, Any], defaults: Mapping[str, Any], prefix: str = ""
):
    # Helm removes nulls when it supplies defaults. Check explicit choices
    # against the chart's own switches before that happens.
    for key, default in defaults.items():
        if key not in given:
            continue
        path = prefix + key
        value = given[key]
        if isinstance(default, bool) and value is None:
            raise ReleaseError(f"{path} is blank. Use true or false.")
        if isinstance(default, dict) and isinstance(value, dict):
            _check_switches(value, default, path + ".")


def _check_choices(given: Mapping[str, Any]):
    import yaml

    if "refresh" in given:
        refresh = given["refresh"]
        if refresh is None or (
            isinstance(refresh, dict) and "enabled" not in refresh
        ):
            raise ReleaseError(
                "Set refresh.enabled to true or false, or remove refresh."
            )
        if isinstance(refresh, dict):
            start_time(refresh)
    defaults = yaml.safe_load((CHART / "values.yaml").read_bytes())
    _check_switches(given, defaults)


def site_overrides(
    namespace: str, options: Sequence[str | Path], *, install: bool
):
    """Check only the operator's settings, before any other values win."""
    locations: dict[str, str] = {}
    overrides = merged_values(namespace, options, locations=locations)
    _check_choices(overrides)
    given = migrate(overrides, announce=True)
    schema = strict_json((CHART / "values.schema.json").read_bytes())
    owners = {"release", "command"}
    if install:
        owners.add("install")
    # A site without the listener may have its own ConfigMaps.
    if install or _uses_listener(_proxy(given)):
        owners.add("frontMachine")
    paths = sorted(_reserved_paths(given, schema, owners))
    if paths:
        lines = [
            f"{path}: the commands set this. Delete it from your settings."
            for path in paths
        ]
        raise ReleaseError("\n".join(lines))
    _normalize_site(given, options)
    _check_catalog(given, locations)
    _logo_path(given, options)
    # The release may supply only a few overrides. Use chart defaults for
    # schema validation, without writing them into the installed values.
    with NamedTemporaryFile() as normalized:
        normalized.write(canonical_json(given))
        normalized.flush()
        values = merged_values(
            namespace,
            ["-f", normalized.name],
            CHART / "values.yaml",
            CHART / "values.schema.json",
            locations=locations,
        )
    _page(values)
    return values


def _catalog(values: dict[str, Any]):
    site = values.get("site")
    if not isinstance(site, dict):
        return
    site.setdefault("filter", "")
    site.setdefault("types", [])
    site.setdefault("fields", {})
    address = site.get("address")
    if isinstance(address, str) and address.startswith("https://"):
        host, slash, path = address[8:].partition("/")
        if host.isascii():
            site["address"] = (
                f"https://{host.lower()}{slash}{path}".removesuffix("/")
            )


def catalog_settings(file: Path):
    """Return the part `site` of a settings file, without Helm."""
    import yaml

    values = yaml.safe_load(site_yaml.checked_yaml(file)) or {}
    if not isinstance(values, dict):
        raise ReleaseError(f"{file.name}: expected settings such as `site:`")
    _catalog(values)
    return values.get("site")


def restart_with_site(site: str | Mapping[str, Any] | None):
    """Start this program again if it has loaded with another site."""
    site = site_settings(site)
    if site != os.environ.get("DEPOSITAR_SITE", ""):
        # The modules read the site when they load.
        os.environ["DEPOSITAR_SITE"] = site
        os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])


def _check_catalog(values: Mapping[str, Any], locations: Mapping[str, str]):
    """Name each wrong key of the CKAN site. The schema knows only its form."""
    try:
        page.read_catalog(values)
    except SiteError as error:
        lines = []
        for index, line in enumerate(str(error).splitlines()):
            key = re.split(": | is missing", line)[0]
            path = error.paths[index] if error.paths else key
            where = helm_errors.place(path, locations) or helm_errors.place(
                key, locations
            )
            lines.append(line.replace(key, key + where, 1))
        raise ReleaseError("\n".join(lines)) from None


def _normalize_site(values: dict[str, Any], options: Sequence[str | Path]):
    """Use the same catalog and folder names for preview and release."""
    _catalog(values)
    shared = values.get("sharedSearches")
    if isinstance(shared, dict):
        for key in ("hostPath", "directory"):
            if isinstance(shared.get(key), str):
                shared[key] = _folder_name(shared[key])
    _folders(values, options)


def _folder_name(name: str):
    if name == "/" or name.endswith("//"):
        return name
    return name.removesuffix("/")


def _folders(values: dict[str, Any], options: Sequence[str | Path]):
    for section in ("agents", "storage"):
        table = values.get(section)
        if not isinstance(table, dict):
            continue
        name = table.get("folder")
        if not isinstance(name, str) or not name:
            continue
        if name.startswith("~"):
            raise ReleaseError(
                f"{section}.folder: write the full path in place of ~"
            )
        if Path(name).is_absolute():
            table["folder"] = _folder_name(name)
        else:
            try:
                table["folder"] = str(
                    page.site_path(options, section, "folder", name)
                )
            except SiteError as error:
                raise ReleaseError(str(error)) from None


def _logo_path(values: Mapping[str, Any], options: Sequence[str | Path]):
    table = values.get("page")
    if not isinstance(table, dict) or not isinstance(
        name := table.get("logo"), str
    ):
        return
    _require(
        re.fullmatch(r"[\w./-]+", name),
        "page.logo: expected a file name beside the YAML",
    )
    try:
        table["logo"] = str(page.site_path(options, "page", "logo", name))
    except SiteError as error:
        raise ReleaseError(str(error)) from None


def _page(values: Mapping[str, Any]):
    try:
        public = page.read_page(values)
        return public, page.read_logo(values, public)
    except SiteError as error:
        raise ReleaseError(str(error)) from None


def require_refresh_user(folder: str | Path, values: Mapping[str, Any]):
    """Stop if the site still names the user of its refresh as before.

    The old names gave this user fewer rights. So the operator has to give the
    name again. Remove after 2027-03-31: every site has released with it.
    """
    installed = strict_json(Path(folder, "installed.json").read_bytes())
    old = [
        f"{part}.{name}"
        for part, name in (
            ("refresh", "capacityReader"),
            ("eligibility", "writer"),
            ("notice", "writer"),
        )
        if (installed.get(part) or {}).get(name)
    ]
    _require(
        not old or (values.get("refresh") or {}).get("user"),
        "refresh.user must name the Kubernetes user of the nightly refresh. "
        f"It replaces {', '.join(old)}",
    )


def installed_inputs(folder: str | Path):
    installed = strict_json(Path(folder, "installed.json").read_bytes())
    return installed.get("inputs") or {}


def show_images(folder: str | Path):
    """Print the images that change. The listener has its own pin."""
    installed, new = (
        strict_json(Path(folder, name).read_bytes()).get("images") or {}
        for name in ("installed.json", "images.json")
    )
    print("Images that change (- installed, + new):")
    # Remove the old key after 2027-03-31.
    pins = {"frontMachineListener", "office-origin"}
    for name in sorted({*installed, *new} - pins):
        if installed.get(name) != new.get(name):
            print(f"- {name}: {installed.get(name, 'none')}")
            print(f"+ {name}: {new.get(name, 'none')}")


def _leaves(values: Mapping[str, Any], prefix: str = ""):
    """Yield the full name of each value."""
    for name, value in values.items():
        if isinstance(value, dict):
            yield from _leaves(value, f"{prefix}{name}.")
        else:
            yield prefix + name, value


# The release sets some of these and refuses another site or nameOverride.
# show_images has the other images.
NOT_CHOSEN = re.compile(
    r"sourceRevision|refresh\.slot|nameOverride|site(\..+)?"
    r"|images\.(?!frontMachineListener$).+"
)


def show_values(installed: Mapping[str, Any], values: Mapping[str, Any]):
    """Name the values that change. Their content can be private."""
    # Compare the JSON, because Python calls 1 and true equal.
    old, new = (
        {name: canonical_json(value) for name, value in _leaves(tree)}
        for tree in (installed, values)
    )
    changed = [
        name
        for name in sorted(old.keys() | new.keys())
        if not NOT_CHOSEN.fullmatch(name) and old.get(name) != new.get(name)
    ]
    print("Values that change (names only):", *changed or ["none"], sep="\n  ")


def require_listener(values: Mapping[str, Any]):
    """Report independent listener errors before reading any certificates."""
    entry, proxy = values["entry"], values["entry"]["proxy"]
    given = {
        "inputs.entryTLS": (values.get("inputs") or {}).get("entryTLS"),
        "entry.origin": entry.get("origin"),
        "entry.proxy.frontMachineCIDR": proxy.get("frontMachineCIDR"),
        "entry.proxy.clientFingerprints": proxy.get("clientFingerprints"),
    }
    missing = [name for name, value in given.items() if not value]
    _require(not missing, f"set {', '.join(missing)}")
    errors = []
    for name, (read, form) in FORMS.items():
        try:
            read(given[name])
        except ValueError:
            errors.append(f"{name}: expected {form}")
    if errors:
        raise ReleaseError("\n".join(errors))


def summaries_enabled(values: Mapping[str, Any]) -> bool | None:
    """Read summary availability from the complete Helm values."""
    models = values.get("models", {})
    enabled = models.get("reranker", {}).get("enabled")
    if isinstance(enabled, bool):
        return enabled and bool(models.get("answer"))
    return None


def entry_mode(namespace: str, name: str):
    """Read the mutable switch without changing a closure during release."""
    error = (
        "inputs.entryMode needs a mutable ConfigMap with the entry switch. "
        "Check the name and the open and previous keys."
    )
    _require(name, error)
    raw = get(namespace, "configmap", name, output="json")
    _require(raw, error)
    switch = strict_json(raw)
    _require(not switch.get("immutable"), error)
    data = switch.get("data") or {}
    _require(isinstance(data, dict), error)
    modes = [data[key] for key in ("open", "previous") if key in data]
    _require(all(value in ("normal", "tightened") for value in modes), error)
    _require(
        data.get("summary", "automatic") in ("manual", "automatic"), error
    )
    switch["data"] = data
    return switch


def render(namespace: str, values: Mapping[str, Any], title: str):
    """Return the files of each object for the site with these values."""
    require_listener(values)
    inputs, proxy = values["inputs"], values["entry"]["proxy"]
    switch = entry_mode(namespace, inputs.get("entryMode", ""))
    policy = values.get("entryPolicy", {})
    if not policy.get("tightened_quotas"):
        _require(
            switch["data"].get("open", switch["data"].get("previous"))
            != "tightened",
            "Set entryPolicy.tightened_quotas first.",
        )
        print("WARNING: To limit the entry, set entryPolicy.tightened_quotas.")
    country = values.get("countryCollector", {})
    collector = None
    if country.get("release"):
        # Match observability.name in the observability chart.
        name = country["release"][:43].removesuffix("-")
        collector = f"{name}-obs-country.{country['namespace']}.svc"
    service, address = ("service", "kube-dns"), "jsonpath={.spec.clusterIP}"
    dns = get("kube-system", *service, output=address).decode()
    _require("." in dns, "kube-dns has no IPv4 address")
    with TemporaryDirectory() as folder:
        for name in ("public-edge.pem", "public-entry.pem"):
            certificate = secret_key(namespace, inputs["entryTLS"], name)
            Path(folder, name).write_bytes(certificate)
        settings = entry_settings.render(
            entry_settings.K3sEntryPolicy(
                values["entry"]["origin"],
                Path(folder),
                title=title,
                **validate_entry_policy(policy),
            ),
            dns_service_ip=dns,
            internal_cidrs=get(
                namespace,
                "nodes",
                output="jsonpath={.items[*].spec.podCIDRs[*]}",
            )
            .decode()
            .split(),
            front_machine_peer=front_machine_address(
                proxy["frontMachineCIDR"]
            ),
            client_fingerprints=proxy["clientFingerprints"],
            country_collector=collector,
            namespace=namespace,
        )
    files = {name: settings[key] for name, key in INPUTS.items()}
    return {**files, LISTENER_SETTINGS: settings["officeOriginSettings"]}


def show_changes(
    namespace: str, name: str, installed: str | None, data: Mapping[str, str]
):
    """Print the lines that change."""
    before = installed and get(
        namespace, "configmap", installed, output="json"
    )
    if not before:
        print(f"+ {name}, which is new")
        return
    before = strict_json(before)["data"]
    for key in sorted(before.keys() | data.keys()):
        old, new = before.get(key, ""), data.get(key, "")
        files = (old.splitlines(), new.splitlines())
        title = f"{name}: {key}"
        for line in unified_diff(*files, title, title, n=0, lineterm=""):
            print(line)


def stored(
    name: str,
    data: Mapping[str, str],
    *,
    salt: bytes | None = None,
    logo: bytes = b"",
):
    """Return an object that never changes, named after its content."""
    content = canonical_json(data) + logo
    if salt is None:
        digest = sha256(content).hexdigest()[:16]
    else:
        # A reader of Pod templates must not be able to test guesses.
        digest = hmac.digest(salt, content, "sha256").hex()
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        **(
            {"binaryData": {"logo.png": b64encode(logo).decode()}}
            if logo
            else {}
        ),
        "metadata": {"name": f"{name}-{digest}"},
        "immutable": True,
        "data": data,
    }


def _check_start(
    installed: Mapping[str, Any] | None, values: Mapping[str, Any]
):
    # Only install changes the timers. It passes the lock of the site folder.
    _require(
        os.environ.get("SITE_FOLDER_LOCK_FD")
        or start_time((installed or {}).get("refresh"))
        == start_time(values.get("refresh")),
        "Only install changes refresh.start. "
        "See nightly-refresh.md#choose-when-it-starts.",
    )


def _release_values(
    namespace: str, folder: str | Path, options: Sequence[str]
):
    # Remove after 2027-03-31: the installed values and the options can still
    # use old names.
    stored, installed = Path(folder, "values.json"), None
    if stored.exists():
        installed = migrate(strict_json(stored.read_bytes()))
        stored.write_bytes(canonical_json(installed))
    values = migrate(merged_values(namespace, options), installed)
    _normalize_site(values, options)
    if values.get("sourceRevision"):
        values.setdefault("nameOverride", "")
    if installed and "nameOverride" in installed:
        _require(
            values.get("nameOverride") == installed["nameOverride"],
            "nameOverride must keep the name on the running Pods",
        )
    _check_start(installed, values)
    if installed and installed.get("sourceRevision"):
        changed = catalog_changes(values.get("site"), installed.get("site"))
        _require(
            not changed,
            f"site changed: {changed}. See update-the-site.md"
            "#make-the-catalog-anew.",
        )
        _require(
            site_settings(values.get("site"))
            == site_settings(installed.get("site")),
            "Only install changes site.name. See another-ckan-site.md.",
        )
        show_values(installed, values)
    if values.get("sourceRevision"):
        refresh = values.setdefault("refresh", {})
        first = "seed" if refresh.get("slot") == "seed" else "first"
        refresh.setdefault("firstSlot", first)
    logo = (values.get("page") or {}).get("logo")
    if isinstance(logo, str):
        if not Path(logo).is_absolute():
            _logo_path(values, options)
        elif installed is not None:
            _require(
                (installed.get("page") or {}).get("logo") == logo,
                "page.logo: expected a file name beside the YAML",
            )
    Path(folder, "normalized.json").write_bytes(canonical_json(values))
    return values


def _entry_files(namespace: str, values: Mapping[str, Any], title: str):
    """Choose the listener, the inner gateway or the site's own settings."""
    proxy = _proxy(values)
    inputs = values.get("inputs", {})
    if _uses_listener(proxy):
        return render(namespace, values, title)
    # A private site can supply its own ConfigMaps. Renew only ours: the
    # commands that Redis allows must follow the website.
    names = {name: inputs.get(key) or "" for name, key in INPUTS.items()}
    ours = {
        name
        for name in ("gateway-settings", "sessions-settings")
        if re.fullmatch(f"({name}-[0-9a-f]{{16}})?", names[name])
    }
    if not inputs.get("entryTLS") or not (
        "gateway-settings" in ours or names["sessions-settings"]
    ):
        ours.clear()
    if (
        names["entry-settings"]
        and "gateway-settings" not in ours
        and not values.get("onlyIndex")
    ):
        print("WARNING: Check the entry switch in your own entrySettings.")
    if not ours:
        return {}
    with NamedTemporaryFile() as file:
        file.write(
            secret_key(namespace, inputs["entryTLS"], "public-entry.pem")
        )
        file.flush()
        files = entry_settings.render_inner(file.name)
    return {name: files[INPUTS[name]] for name in INPUTS if name in ours}


def _settings_objects(
    namespace: str,
    folder: str,
    values: Mapping[str, Any],
    files: dict[str, dict[str, str]],
    public: Mapping[str, Any],
    logo: bytes,
):
    """Show the changes and bind the new names into the Helm values."""
    if gateway := files.get("gateway-settings"):
        gateway_config.add_page(gateway, public)
    installed = installed_inputs(folder) | values.get("inputs", {})
    installed = {name: installed.get(key) for name, key in INPUTS.items()}
    installed[LISTENER_SETTINGS] = _proxy(values).get("settings")
    country = values.get("countryCollector", {}).get("release")
    objects, names = [], {}
    print("Settings that change (- installed, + new):")
    for name, data in files.items():
        show_changes(namespace, name, installed[name], data)
        picture = logo if name == "gateway-settings" else b""
        objects.append(stored(name, data, logo=picture))
        names[name] = objects[-1]["metadata"]["name"]
    inputs = {INPUTS[name]: names[name] for name in INPUTS if name in names}
    bindings = {"inputs": inputs}
    if LISTENER_SETTINGS in names:
        bindings["entry"] = {"proxy": {"settings": names[LISTENER_SETTINGS]}}
    if country and "entry-settings" in names:
        bindings["countryCollector"] = {
            "entrySettings": names["entry-settings"]
        }
    return objects, bindings


def _check_embedding(
    namespace: str, values: Mapping[str, Any], refresh_root: str
):
    """Check the catalog that the API will serve before writing any objects."""
    identity = values.get("identity", {})
    if values.get("onlyIndex") or not identity.get("bundle"):
        return
    digest = identity["embeddingManifest"]
    refresh_binding.require_known_model(digest)
    if refresh_root:
        with as_owner(refresh_root):
            active = refresh_binding.served_by_refresh(refresh_root)
            _require(
                active["slot"] == values["refresh"]["slot"],
                "refresh journal active slot",
            )
            if active["slot"] not in FIRST_SLOTS:
                refresh_binding.require_embedding(active, digest)
                return
    storage = values.get("storage", {})
    if folder := storage.get("folder"):
        root = Path(folder, "catalog")
    else:
        root = volume_folder(namespace, values["inputs"]["catalogBundle"])
    path = root / storage.get("bundle", "")
    _require(
        path.is_relative_to(root) and ".." not in path.parts, "storage.bundle"
    )
    with as_owner(refresh_root) if refresh_root else nullcontext():
        refresh_binding.require_embedding(
            {**identity, "bundle_path": path, "bundle_id": identity["bundle"]},
            digest,
        )


def _dictionary_folder(namespace: str, values: Mapping[str, Any]):
    if folder := values.get("storage", {}).get("folder"):
        return Path(folder, "dictionary")
    # A site made by hand can mount a separate local volume.
    return volume_folder(namespace, values["inputs"]["catalogDictionary"])


def volume_folder(namespace: str, claim: str):
    """Find the local folder bound to this site's claim."""
    pvc = strict_json(get(namespace, "pvc", claim, output="json"))
    pv = strict_json(
        get(namespace, "pv", pvc["spec"]["volumeName"], output="json")
    )
    spec = pv["spec"]
    ref = spec["claimRef"]
    if (ref["namespace"], ref["name"]) != (namespace, claim):
        raise ValueError
    local = spec.get("local") or spec["hostPath"]
    path = Path(local["path"])
    if not path.is_absolute():
        raise ValueError
    return path


def _dictionary(namespace: str, values: Mapping[str, Any]):
    """Compare the mounted dictionary with this release before writing."""
    source = CHART.parents[1] / "config/opensearch/dictionary"
    error = (
        "Check the index dictionary. See docs/guide/operations/"
        "release.md#the-index-dictionary."
    )
    try:
        folder = _dictionary_folder(namespace, values)
        for line in (source / "SHA256SUMS").read_text().splitlines():
            digest, name = line.split()
            file = folder / name
            _require(sha256(file.read_bytes()).hexdigest() == digest, error)
    except (OSError, KeyError, ValueError, TypeError):
        raise ReleaseError(error) from None


def main(*arguments: str):
    if arguments[0] == "--check-site":
        _, namespace, *options = arguments
        site_overrides(namespace, options, install=False)
        return
    pull_only = arguments[0] == "--pull-only"
    namespace, folder, *options = arguments[pull_only:]
    refresh_root = ""
    if options[:1] == ["--refresh-root"]:
        _, refresh_root, *options = options
    show_images(folder)
    values = _release_values(namespace, folder, options)
    if not pull_only:
        _check_embedding(namespace, values, refresh_root)
    if values.get("storage", {}).get("folder") or values.get("inputs", {}).get(
        "catalogDictionary"
    ):
        _dictionary(namespace, values)
    public, logo = _page(values)
    require_refresh_user(folder, values)
    chosen = Path(folder, "settings.json")
    files = _entry_files(namespace, values, public["title"])
    if not files:
        chosen.write_text("{}")
        return
    objects, bindings = _settings_objects(
        namespace, folder, values, files, public, logo
    )
    chosen.write_text(json.dumps(bindings))
    if pull_only:
        return
    store = Path(folder, "objects.json")
    items = {"apiVersion": "v1", "kind": "List", "items": objects}
    store.write_text(json.dumps(items))
    scope, arguments = ("--namespace", namespace), ("--server-side", "-f")
    applied = commands._run(
        "kubectl", scope, "apply", (*arguments, store), timeout=60
    )
    print(applied.decode(), end="")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError, KeyError, TypeError) as error:
        # Other messages can repeat what they read.
        known = isinstance(error, (ReleaseError, PublicEntryError))
        sys.exit(f"k3s_settings_failed ({error if known else 'values'})")
