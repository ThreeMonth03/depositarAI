"""Make each file and object that the chart needs, unless it exists.

The folder `private` holds the passwords and the CAs, so that a new cluster on
this machine gets the same ones.
"""

import os
import secrets
import shutil
import ssl
import subprocess
from base64 import b64encode
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from functools import partial
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from depositarai import eligibility, private_io
from depositarai.catalog import embedding
from depositarai.conditions.found_facts import FOLDER
from depositarai.operations.catalog.access import BINDING_NAME, SECRET_NAME
from depositarai.operations.deployment import opensearch_tls, tls
from depositarai.operations.deployment.certificate_check import RENEW, RENEW_CA
from depositarai.operations.deployment.release.settings import get, stored
from depositarai.operations.deployment.storage import VOLUMES
from depositarai.operations.metadata_sync import cache
from depositarai.operations.models.preparation import (
    embedding_manifest_paths,
    import_embedding,
)
from depositarai.operations.shared.openssl import CERT_BEGIN, expiry
from depositarai.operations.shared.paths import repository_root
from depositarai.secrets import read_secret
from depositarai.serialization import strict_json

ROOT = repository_root()
OPENSEARCH = ROOT / "deploy/config/opensearch"
EMBEDDING = (
    "https://huggingface.co/ggml-org/embeddinggemma-2-GGUF/resolve/"
    "6ea3e3a309d12a4779cfda98b8c19800d2d5da71/embeddinggemma-2-Q8_0.gguf"
)
# What the first installation needs on the disk of the site, with the
# embedding model and the images. A local answer model comes on top.
SITE_BYTES = 60_000_000_000
EMBEDDING_BYTES = 400_000_000
ANSWER_BYTES = 14_000_000_000
LISTS = {
    "withdrawals": "withdrawals",
    "notice": "notice",
    "entryMode": "entry-mode",
}
INDEX_CA = "index-ca/root-ca.pem"
# The inputs of the chart that are Secrets, and their files in `private`.
SECRETS = {
    "catalogTLS": [
        INDEX_CA,
        "index/node.pem",
        "index/node-key.pem",
        "internal_users.yml",
    ],
    "sessionsCredentials": ["session_redis_password"],
    "gatewayTLS": [
        "site/ca.pem",
        "site/native-gateway.pem",
        "site/native-gateway.key",
    ],
    "entryCredentials": [
        "antibot-signing-key",
        "edge-key",
        "guest-session-secret",
        "redis-password",
    ],
    "entryTLS": [
        "site/ca.pem",
        "site/public-edge.pem",
        "site/public-edge.key",
        "site/public-entry.pem",
        "site/public-entry.key",
        "office-hop-ca.pem",
        "hop/public-edge-hop.pem",
        "hop/public-edge-hop.key",
    ],
}
MODEL_FOLDER = "models/embedding"
KEY_SALT = "service-key-salt"
PASSWORDS = (
    "api_key",
    "index-admin",
    KEY_SALT,
    *SECRETS["sessionsCredentials"],
)
PASSWORDS += (*SECRETS["entryCredentials"],)
# The certificates in each folder of `private`
PEERS = {
    "index": {"node": "peer"},
    "site": tls.NATIVE_PEERS,
    "hop": tls.ENTRY_HOP_PEERS,
}


def write(path: Path, text: str):
    """Write a file that only this user can read, in one step."""
    with private_io.opened_directory(path.parent) as folder:
        private_io.write_file(
            folder, path.name, text.encode(), replace=True, max_bytes=2**20
        )


def check_model(folder: Path, digest: str):
    """Refuse a model folder that doesn't have the model of the settings."""
    model = folder / MODEL_FOLDER
    if digest == embedding.MODEL_DIGEST and not model.exists():
        # The installation downloads this one.
        return
    paths = [model / p for p in embedding_manifest_paths(embedding.MODEL)]
    if not all(
        path.is_file() and sha256(path.read_bytes()).hexdigest() == digest
        for path in paths
    ):
        raise ValueError(
            f"{model} doesn't have the model that "
            "identity.embeddingManifest names. Put it there first, or correct "
            "the setting. See deploy/models/README.md#embedding-model"
        )


def make_files(folder: Path):
    """Make the folders, the passwords, the certificates and the model."""
    private = folder / "private"
    for path in (private, folder / "build", *(folder / v for v in VOLUMES)):
        path.mkdir(mode=0o700, exist_ok=True)
    # The hourly check can write in this folder before the first refresh, and
    # a refresh takes only an empty folder or one that it knows.
    with cache.locked_cache(folder / "cache"):
        # Kubernetes would make it as root, and then nobody else can write.
        (folder / "cache" / FOLDER).mkdir(mode=0o700, exist_ok=True)
    for name in PASSWORDS:
        if not (private / name).exists():
            write(private / name, secrets.token_hex(32))
        try:
            read_secret(private / name)
        except ValueError as error:
            raise ValueError(f"{private / name}: {error}") from None
    users = private / "internal_users.yml"
    if not users.exists():
        write(users, _index_users((private / "index-admin").read_text()))
    _certificates(private)
    write(private / "office-hop-ca.pem", (private / "hop/ca.pem").read_text())
    words = OPENSEARCH / "dictionary"
    shutil.copytree(words, folder / "dictionary", dirs_exist_ok=True)
    # The folder `models` can have files of the operator beside this model.
    model, file = folder / MODEL_FOLDER, folder / "build/embedding.gguf"
    if not model.exists():
        _make(model, _download_embedding, file)
    file.unlink(missing_ok=True)


def _make(folder: Path, fill: Callable[..., None], *source: Path):
    """Fill the folder beside its place, so that a half one is never there."""
    new = folder.with_name(f".{folder.name}.new")
    shutil.rmtree(new, ignore_errors=True)
    fill(*source, new)
    if not folder.exists():
        new.rename(folder)
        return
    # Keep what others put there. The key of a CA comes before its
    # certificate, so after a stop in between, the next run makes both again.
    for file in sorted(new.iterdir()):
        file.replace(folder / file.name)
    new.rmdir()


def _index_users(password: str):
    """Name the administrator of the index with a hash of the password."""
    line = subprocess.run(
        ["htpasswd", "-niBC", "12", "admin"],
        input=password,
        capture_output=True,
        check=True,
        text=True,
    ).stdout
    template = (OPENSEARCH / "internal_users.yml.in").read_text()
    return template.replace("__ADMIN_HASH__", line.strip().split(":", 1)[1])


def ends(pem: bytes, left: timedelta = timedelta()):
    """Tell whether this certificate ends within this time."""
    return expiry(pem) <= datetime.now(timezone.utc) + left


def _missing(file: Path, left: timedelta):
    """Tell whether the certificate isn't there, or ends within this time."""
    try:
        return ends(file.read_bytes(), left)
    except FileNotFoundError:
        return True


def key_file(private: Path, name: str):
    """Return the file of a password, or of the key of a certificate."""
    if name in PASSWORDS:
        return private / name
    group = "hop" if name in tls.ENTRY_HOP_PEERS else "site"
    return private / group / f"{name}.key"


def replace_key(private: Path, name: str):
    """Write a new password, or a new key together with its certificate."""
    file = key_file(private, name)
    if name in PASSWORDS:
        write(file, secrets.token_hex(32))
        return
    _replace_pair(file.parent, name)


def _pair(folder: Path, peer: str):
    """Return the files of a key and of its certificate."""
    index = folder.name == "index"
    key = opensearch_tls.NODE_KEY if index else f"{peer}.key"
    return folder / key, folder / f"{peer}.pem"


def _issue(group: str, peers: Mapping[str, str], ca: Path, folder: Path):
    if group == "index":
        opensearch_tls.issue_node(
            ca, folder, dns_name="opensearch-search", loopback_ip="127.0.0.1"
        )
    else:
        tls.issue_generation(ca, folder, peers, days=365)


def _replace_pair(folder: Path, peer: str):
    """Write a new key together with its certificate, and nothing else."""
    group = folder.name
    key, pem = _pair(folder, peer)
    with TemporaryDirectory(dir=folder.parent) as tmp:
        new = Path(tmp) / "new"
        ca = folder.with_name(f"{group}-ca")
        _issue(group, {peer: PEERS[group][peer]}, ca, new)
        if group != "index":
            write(folder / tls.CA_CERT, (new / tls.CA_CERT).read_text())
        # Two writes could leave a key with the certificate of another one.
        # So one file takes both, and _leaf separates them.
        write(key, (new / key.name).read_text() + (new / pem.name).read_text())


def _leaf(folder: Path, peer: str):
    """Finish the change of a key, and tell whether it needs a new one."""
    key, pem = _pair(folder, peer)
    if not key.exists():
        return True
    body, marker, cert = key.read_bytes().partition(CERT_BEGIN)
    if marker:
        write(pem, (marker + cert).decode("ascii"))
        write(key, body.decode("ascii"))
    if _missing(pem, RENEW):
        return True
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(pem, key, password="")
    except ssl.SSLError:
        raise ValueError(f"{key} and {pem} don't belong together") from None
    return False


def _certificates(private: Path):
    """Issue the certificates that are missing or end soon."""
    authority = partial(tls.create_ca, days=opensearch_tls.CA_DAYS)
    for group, root, create in (
        ("index", INDEX_CA, opensearch_tls.create_ca),
        ("site", "site-ca/ca.pem", authority),
        ("hop", "hop-ca/ca.pem", authority),
    ):
        ca, folder, peers = private / root, private / group, PEERS[group]
        if _missing(ca, RENEW_CA):
            # Nobody trusts the certificates of the old CA after this.
            for peer in peers:
                _pair(folder, peer)[0].unlink(missing_ok=True)
            _make(ca.parent, create)
        if not folder.exists():
            _make(folder, partial(_issue, group, peers), ca.parent)
        for peer in peers:
            if _leaf(folder, peer):
                _replace_pair(folder, peer)
                _leaf(folder, peer)


def _download_embedding(file: Path, folder: Path):
    """Download the one model that every site runs itself."""
    download = ROOT / "scripts/ci/install/install-common.sh"
    if not file.exists():
        print("Downloading the embedding model, 0.3 GB.", flush=True)
        subprocess.run(
            ["bash", download, EMBEDDING, embedding.WEIGHTS_DIGEST, file],
            env={**os.environ, "DOWNLOAD_MAX_SECONDS": "7200"},
            check=True,
        )
    folder.mkdir(mode=0o700)
    import_embedding(file, folder)


def secret(key: str, files: Mapping[str, bytes], *, salt: bytes | None = None):
    """Return a Secret for an input of the chart, with these files."""
    data = {name: b64encode(text).decode() for name, text in files.items()}
    return {**stored(key.lower(), data, salt=salt), "kind": "Secret"}


def service_keys(folder: Path, keys: Mapping[str, str]):
    """Name the immutable copies of the keys that passed the checks.

    A first installation has no salt yet, so no key can count as installed.
    """
    path = folder / "private" / KEY_SALT
    if not keys or not path.exists():
        return {}
    salt = bytes.fromhex(read_secret(path))
    return {
        name: secret("servicekey", {"key": key.encode()}, salt=salt)
        for name, key in keys.items()
    }


def objects(folder: Path):
    """Return each object that never changes, by its input of the chart."""
    names = ("opensearch.yml", "roles.yml", "roles_mapping.yml")
    settings = {name: (OPENSEARCH / name).read_text() for name in names}
    rows = {"catalogSettings": stored("catalogsettings", settings)}
    for key, paths in SECRETS.items():
        files = [folder / "private" / path for path in paths]
        rows[key] = secret(
            key, {file.name: file.read_bytes() for file in files}
        )
    return rows


def reader(folder: Path, record: Mapping[str, Any]):
    """Return what the search API needs to read the index of this catalog."""
    work = folder / "build" / record["bundle_id"]
    binding = {BINDING_NAME: (work / BINDING_NAME).read_text()}
    files = {"api_key": (folder / "private/api_key").read_bytes()}
    files["index_query_password"] = (work / SECRET_NAME).read_bytes()
    return {
        "queryBinding": stored("querybinding", binding),
        "queryCredentials": secret("queryCredentials", files),
    }


def _withdrawal_name(namespace: str, installed: Mapping[str, Any]):
    # Remove after 2027-03-31: older charts call the input eligibility.
    previous = installed.get("inputs", {})
    name = previous.get("withdrawals") or previous.get("eligibility")
    if name:
        return name

    # Uninstall leaves the lists but removes the Helm values.
    copies = {}
    for key in ("eligibility", "withdrawals"):
        raw = get(namespace, "configmap", key, output="json")
        if raw:
            row = strict_json(raw)
            copies[key] = (row.get("data") or {}, row.get("binaryData") or {})
    if len(copies) == 2 and copies["eligibility"] != copies["withdrawals"]:
        raise ValueError(
            "The ConfigMaps eligibility and withdrawals differ. "
            "Keep all withdrawals in withdrawals, then remove eligibility "
            "before installing again."
        )
    return (
        "withdrawals"
        if "withdrawals" in copies or not copies
        else "eligibility"
    )


def lists(namespace: str, installed: Mapping[str, Any]):
    """Keep the existing list even when its ConfigMap has the old name."""
    names = LISTS.copy()
    names["withdrawals"] = _withdrawal_name(namespace, installed)
    empty = {eligibility.FILE_NAME: eligibility.encode(0, {}).decode()}
    data = {"withdrawals": empty, "entryMode": {"open": "normal"}}
    kind = {"apiVersion": "v1", "kind": "ConfigMap"}
    previous = installed.get("inputs", {})
    missing = {}
    for key, name in names.items():
        if get(namespace, "configmap", name, output="name"):
            continue
        # Recreating a lost switch could reopen the site or show a
        # withdrawn dataset. Only a new site may take the defaults.
        if key in data and name in previous.values():
            raise ValueError(
                f"Restore the ConfigMap {name} before installing."
            )
        missing[key] = {
            **kind,
            "metadata": {"name": name},
            "data": data.get(key, {}),
        }
    return names, missing


def _answer_bytes(folder: Path, roles: Mapping[str, Mapping[str, Any]]):
    from . import models

    if models.local_answer(roles) and not (folder / "models/api").exists():
        return ANSWER_BYTES
    return 0


def required_install_bytes(
    folder: Path, roles: Mapping[str, Mapping[str, Any]]
):
    """Include the answer download if it has not started yet."""
    return SITE_BYTES + _answer_bytes(folder, roles)


def bytes_before_images(folder: Path, roles: Mapping[str, Mapping[str, Any]]):
    """Count the models that the installation downloads before the images."""
    size = _answer_bytes(folder, roles)
    if not (folder / MODEL_FOLDER).exists():
        size += EMBEDDING_BYTES
    return size
