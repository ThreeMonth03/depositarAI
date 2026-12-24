"""Show what a release changes, and store the settings of the site's entry.

  k3s_settings [--pull-only] NAMESPACE FOLDER [HELM_OPTION...]

The release script puts the installed values and the images of its commit into
the folder. This program compares the images, renders the settings from the
commit, and writes the Helm values that name them into the same folder. With
--pull-only, it stores nothing in the cluster.

An object is named after a hash of its content. So settings that stay the same
keep their name, and each Helm revision names the settings that it ran with.
"""

import json
import sys
from base64 import b64decode, b64encode
from difflib import unified_diff
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from depositarai.operations.deployment import k3s_assets
from depositarai.operations.deployment.k3s_release_commands import (
    ReleaseError,
    _require,
    _run,
)
from depositarai.operations.deployment.public_entry.antibot import (
    challenge_store_secret,
)
from depositarai.operations.deployment.public_entry.profile import (
    PublicEntryError,
    validate_entry_policy,
)
from depositarai.serialization import canonical_json, strict_json

# The value of `inputs` that names each object.
INPUTS = {
    "entry-settings": "entrySettings",
    "gateway-settings": "gatewaySettings",
    "sessions-settings": "sessionsSettings",
    "antibot-store": "antibotStore",
}
SECRET = "antibot-store"  # Its Anubis policy holds a password.
OFFICE = "office-origin-settings"  # `cutover.office.settings` names it.


def _get(namespace, *what, output):
    arguments = (*what, "--ignore-not-found", "-o", output)
    scope = ("--namespace", namespace)
    return _run("kubectl", scope, "get", arguments, timeout=20)


def _secret_key(namespace, name, key):
    """Read only this key, because others can be private keys."""
    path = "jsonpath={.data." + key.replace(".", r"\.") + "}"
    value = _get(namespace, "secret", name, output=path)
    _require(value, f"the Secret {name} has no {key}")
    return b64decode(value)


def merged_values(namespace, options):
    """Let Helm merge the options, with a chart that prints its values."""
    with TemporaryDirectory() as folder:
        chart = {"apiVersion": "v2", "name": "options", "version": "0.0.0"}
        Path(folder, "Chart.yaml").write_text(json.dumps(chart))
        template = Path(folder, "templates/values.yaml")
        template.parent.mkdir()
        template.write_text("{{ toJson .Values }}")
        scope, arguments = ("--namespace", namespace), ("options", folder)
        text = _run(
            "helm", scope, "template", (*arguments, *options), timeout=60
        )
    return strict_json(text.splitlines()[-1])


def show_images(folder):
    """Print the images that change. The office origin has its own pin."""
    installed, new = (
        strict_json(Path(folder, name).read_bytes()).get("images") or {}
        for name in ("installed.json", "images.json")
    )
    print("Images that change (- installed, + new):")
    for name in sorted({*installed, *new} - {"office-origin"}):
        if installed.get(name) != new.get(name):
            print(f"- {name}: {installed.get(name, 'none')}")
            print(f"+ {name}: {new.get(name, 'none')}")


def render(namespace, values):
    """Return the files of each object for the site with these values."""
    inputs, office = values["inputs"], values["cutover"]["office"]
    _require(
        values.get("entryPolicy") and office.get("clientFingerprints"),
        "set entryPolicy and cutover.office.clientFingerprints",
    )
    country = values.get("countryCollector", {})
    collector = None
    if country.get("release"):
        collector = "{release}-obs-country.{namespace}.svc".format(**country)
    service, address = ("service", "kube-dns"), "jsonpath={.spec.clusterIP}"
    dns = _get("kube-system", *service, output=address).decode()
    _require("." in dns, "kube-dns has no IPv4 address")
    with TemporaryDirectory() as folder:
        for name in ("public-edge.pem", "public-entry.pem"):
            certificate = _secret_key(namespace, inputs["entryTLS"], name)
            Path(folder, name).write_bytes(certificate)
        settings = k3s_assets.render(
            k3s_assets.K3sEntryPolicy(
                values["cutover"]["publicOrigin"],
                Path(folder),
                **validate_entry_policy(values["entryPolicy"]),
            ),
            dns_service_ip=dns,
            internal_cidrs=_get(
                namespace,
                "nodes",
                output="jsonpath={.items[*].spec.podCIDRs[*]}",
            )
            .decode()
            .split(),
            office_peer=office["vmCIDR"].removesuffix("/32"),
            client_fingerprints=office["clientFingerprints"],
            country_collector=collector,
        )
    password = _secret_key(
        namespace, inputs["antibotStore"], "antibot-redis-password"
    )
    settings["antibotStore"] = challenge_store_secret(password.decode())
    files = {name: settings[key] for name, key in INPUTS.items()}
    return {**files, OFFICE: settings["officeOriginSettings"]}


def show_changes(namespace, name, installed, data):
    """Print the lines that change. Of the Secret, print only file names."""
    kind = "secret" if name == SECRET else "configmap"
    before = installed and _get(namespace, kind, installed, output="json")
    before = strict_json(before)["data"] if before else {}
    if name == SECRET:
        before = {key: b64decode(old).decode() for key, old in before.items()}
    for key in sorted(before.keys() | data.keys()):
        old, new = before.get(key, ""), data.get(key, "")
        if name == SECRET:
            lines = [] if old == new else [f"{name}: {key}"]
        else:
            files = (old.splitlines(), new.splitlines())
            title = f"{name}: {key}"
            lines = unified_diff(*files, title, title, n=0, lineterm="")
        for line in lines:
            print(line)


def stored(name, data):
    """Return an object that never changes, named after its content."""
    digest = sha256(canonical_json(data)).hexdigest()[:16]
    secret = name == SECRET
    if secret:
        data = {k: b64encode(v.encode()).decode() for k, v in data.items()}
    return {
        "apiVersion": "v1",
        "kind": "Secret" if secret else "ConfigMap",
        "metadata": {"name": f"{name}-{digest}"},
        "immutable": True,
        "data": data,
    }


def main(*arguments):
    pull_only = arguments[0] == "--pull-only"
    namespace, folder, *options = arguments[pull_only:]
    show_images(folder)
    values = merged_values(namespace, options)
    chosen = Path(folder, "settings.json")
    if not values.get("cutover", {}).get("office", {}).get("enabled"):
        chosen.write_text("{}")
        return
    installed = {
        name: values["inputs"].get(key) for name, key in INPUTS.items()
    } | {OFFICE: values["cutover"]["office"].get("settings")}
    country = values.get("countryCollector", {}).get("release")
    objects, names = [], {}
    print("Settings that change (- installed, + new):")
    for name, data in render(namespace, values).items():
        show_changes(namespace, name, installed[name], data)
        objects.append(stored(name, data))
        names[name] = objects[-1]["metadata"]["name"]
    values = {
        "inputs": {key: names[name] for name, key in INPUTS.items()},
        "cutover": {"office": {"settings": names[OFFICE]}},
    }
    if country:
        values["countryCollector"] = {"entrySettings": names["entry-settings"]}
    chosen.write_text(json.dumps(values))
    if pull_only:
        return
    store = Path(folder, "objects.json")
    items = {"apiVersion": "v1", "kind": "List", "items": objects}
    store.write_text(json.dumps(items))
    scope, arguments = ("--namespace", namespace), ("--server-side", "-f")
    applied = _run("kubectl", scope, "apply", (*arguments, store), timeout=60)
    print(applied.decode(), end="")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError, KeyError, TypeError) as error:
        # Other messages can repeat what they read.
        known = isinstance(error, ReleaseError | PublicEntryError)
        detail = getattr(error, "detail", "") if known else ""
        shown = f"{error}: {detail}" if detail else error
        sys.exit(f"k3s_settings_failed ({shown if known else 'values'})")
