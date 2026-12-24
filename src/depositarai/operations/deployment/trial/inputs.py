"""Make what the chart needs for a trial, in one private folder."""

import json
import os
import secrets
import shutil
from base64 import b64encode
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from string import Template

from depositarai import eligibility, private_io
from depositarai.catalog.embedding import MODEL_DIGEST
from depositarai.operations.catalog import access
from depositarai.operations.deployment import (
    edge_assets,
    opensearch_tls,
    redis_session_assets,
    tls,
)
from depositarai.operations.deployment.refresh.record import NAMESPACE
from depositarai.operations.deployment.trial import checks, commands, models
from depositarai.operations.deployment.trial.commands import TrialError
from depositarai.operations.shared.paths import repository_root
from depositarai.secrets import read_secret
from depositarai.serialization import strict_json

RECORD = "trial.json"
DEPLOY = repository_root() / "deploy"
OPENSEARCH = DEPLOY / "config/opensearch"
VOLUME = DEPLOY / "k3s/shadow-volume.yaml.in"
MAX_BYTES = 1024**2
CERTIFICATE_DAYS = 365
# The claim, its folder and its size. The download makes the bundle's folder.
VOLUMES = {
    "trial-models": (models.FOLDER, "64Gi"),
    "trial-bundle": ("bundle", "1Gi"),
    "trial-dictionary": ("dictionary", "1Gi"),
    "trial-code": ("code", "1Gi"),
    "trial-work": ("work", "2Gi"),
    "data-index-opensearch-search-0": ("index", "32Gi"),
    "data-sessions-session-redis-0": ("sessions", "512Mi"),
}
INPUTS = {
    "modelCache": "trial-models",
    "catalogBundle": "trial-bundle",
    "catalogDictionary": "trial-dictionary",
    "catalogSettings": "trial-index-settings",
    "catalogTLS": "trial-index-tls",
    "queryBinding": "trial-query-binding",
    "queryCredentials": "trial-query",
    "eligibility": "trial-eligibility",
    "notice": "trial-notice",
    "sessionsSettings": "trial-sessions-settings",
    "sessionsCredentials": "trial-sessions",
    "gatewaySettings": "trial-gateway-settings",
    "gatewayTLS": "trial-gateway-tls",
}
ADMIN = "trial-index-admin"


@dataclass(frozen=True)
class Trial:
    """What stays the same from the first start until the trial is removed."""

    folder: Path
    # Every object that we make in the cluster carries it or is inside of one
    # that does.
    mark: str
    cluster: str
    revision: str
    site: str
    images: Mapping[str, str]

    @classmethod
    def load(cls, folder):
        """Return the trial that a folder holds, or None."""
        try:
            raw = (folder / RECORD).read_bytes()
        except FileNotFoundError:
            return None
        values = strict_json(raw)
        if values["folder"] != str(folder):
            raise TrialError(
                f"The trial in {folder} was made in {values['folder']}, and "
                "it works only there. Nothing was changed."
            )
        return cls(**values | {"folder": folder})

    def save(self):
        values = asdict(self) | {"folder": str(self.folder)}
        write(self.folder / RECORD, json.dumps(values))

    def volume(self, claim):
        """Name a volume. The names are shared by the whole cluster."""
        return f"trial-{self.mark}-{VOLUMES[claim][0]}"


def write(path, text):
    """Write a file that only this user can read, in one step."""
    folder = private_io.open_directory(path.parent)
    try:
        private_io.write_file(
            folder, path.name, text.encode(), replace=True, max_bytes=MAX_BYTES
        )
    finally:
        os.close(folder)


def make_secrets(folder):
    """Make each password, key and certificate that isn't there yet."""
    for name in ("api-key", "index-admin", "sessions-password", "index-users"):
        path = folder / name
        if path.exists():
            continue
        text = secrets.token_hex(32)
        if name == "index-users":
            text = _index_users(read_secret(folder / "index-admin"))
        write(path, text)
    if not (folder / "index-ca").exists():
        opensearch_tls.create_ca(folder / "index-ca")
    if not (folder / "index-node").exists():
        opensearch_tls.issue_node(
            folder / "index-ca",
            folder / "index-node",
            dns_name="opensearch-search",
            loopback_ip="127.0.0.1",
        )
    if not (folder / "site-ca").exists():
        tls.create_ca(folder / "site-ca")
    if not (folder / "site-certificates").exists():
        tls.issue_generation(
            folder / "site-ca",
            folder / "site-certificates",
            tls.NATIVE_PEERS,
            days=CERTIFICATE_DAYS,
        )


def _index_users(password):
    """Name the administrator of the index with a hash of the password."""
    line = commands.run("htpasswd", "-niBC", "12", "admin", data=password)
    template = (OPENSEARCH / "internal_users.yml.in").read_text()
    return template.replace("__ADMIN_HASH__", line.strip().split(":", 1)[1])


def _object(kind, name, files):
    encoded = files
    if kind == "Secret":
        encoded = {
            key: b64encode(text.encode()).decode()
            for key, text in files.items()
        }
    metadata = {"name": name, "namespace": NAMESPACE}
    return json.dumps(
        {
            "apiVersion": "v1",
            "kind": kind,
            "metadata": metadata,
            "data": encoded,
        }
    )


def _files(folder, *names):
    return {name: (folder / name).read_text() for name in names}


def create(trial, node, bundle):
    """Create the namespace, the volumes and everything but the read-only
    user of the index.
    """
    folder = trial.folder
    name = node["metadata"]["name"]
    namespace = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {
            "name": NAMESPACE,
            "labels": {checks.MARK_LABEL: trial.mark},
        },
    }
    commands.apply([json.dumps(namespace)])
    commands.kubectl(
        "label", "node", name, f"{checks.NODE_LABEL}={trial.mark}"
    )
    shutil.copytree(
        OPENSEARCH / "dictionary", folder / "dictionary", dirs_exist_ok=True
    )
    commands.apply(
        [
            *_volumes(trial, node, bundle),
            *_settings(folder),
            *_credentials(folder),
        ]
    )


def _volumes(trial, node, bundle):
    template = Template(VOLUME.read_text())
    for claim, (name, size) in VOLUMES.items():
        path = bundle if claim == "trial-bundle" else trial.folder / name
        path.mkdir(mode=0o700, exist_ok=True)
        yield template.substitute(
            SHADOW_PV=trial.volume(claim),
            SHADOW_CLAIM=claim,
            SHADOW_CAPACITY=size,
            # Inside the quotes of YAML, the rules of JSON hold.
            SHADOW_PATH=json.dumps(str(path))[1:-1],
            SHADOW_NODE_HOSTNAME=checks.labels(node)["kubernetes.io/hostname"],
        )


def _settings(folder):
    serial = tls.certificate_serial(
        folder / "site-certificates/public-entry.pem"
    )
    for key, files in {
        "catalogSettings": _files(
            OPENSEARCH, "opensearch.yml", "roles.yml", "roles_mapping.yml"
        ),
        "eligibility": {
            eligibility.FILE_NAME: eligibility.encode(0, {}).decode()
        },
        "notice": {},
        "sessionsSettings": {
            "start.sh": redis_session_assets.START,
            "redis.conf": redis_session_assets.CONFIG,
        },
        "gatewaySettings": {
            "active.conf": edge_assets.render_cluster_gateway(serial)
        },
    }.items():
        yield _object("ConfigMap", INPUTS[key], files)


def _credentials(folder):
    index = _files(folder / "index-ca", opensearch_tls.CA_CERT) | _files(
        folder / "index-node",
        opensearch_tls.NODE_CERT,
        opensearch_tls.NODE_KEY,
    )
    index["internal_users.yml"] = (folder / "index-users").read_text()
    gateway = _files(
        folder / "site-certificates",
        tls.CA_CERT,
        "native-gateway.pem",
        "native-gateway.key",
    )
    admin = {"opensearch_admin_password": read_secret(folder / "index-admin")}
    sessions = {
        "session_redis_password": read_secret(folder / "sessions-password")
    }
    yield _object("Secret", INPUTS["catalogTLS"], index)
    yield _object("Secret", INPUTS["gatewayTLS"], gateway)
    yield _object("Secret", INPUTS["sessionsCredentials"], sessions)
    yield _object("Secret", ADMIN, admin)


def add_read_only_user(folder):
    """Give the search API its user of the index."""
    query = folder / "query"
    binding = _files(query, access.BINDING_NAME)
    keys = {
        "api_key": read_secret(folder / "api-key"),
        "index_query_password": read_secret(query / access.SECRET_NAME),
    }
    commands.apply(
        [
            _object("ConfigMap", INPUTS["queryBinding"], binding),
            _object("Secret", INPUTS["queryCredentials"], keys),
        ]
    )


def values(trial, node, catalog):
    """Return the values of the chart for the build and for the site."""
    return {
        "prepared": True,
        "sourceRevision": trial.revision,
        "site": trial.site,
        "images": trial.images,
        "placement": {"dataNodeLabel": trial.mark},
        "cutover": {"nodeName": node},
        "identity": {
            "uid": os.getuid(),
            "gid": os.getgid(),
            "embeddingManifest": MODEL_DIGEST,
            **catalog["identity"],
        },
        "inputs": INPUTS,
        "catalogStaging": {
            "sourceClaim": "trial-code",
            "workClaim": "trial-work",
            "credentials": ADMIN,
            # The longest time for one run. The next one goes on.
            "wallSeconds": 36000,
            **catalog["catalogStaging"],
        },
    }
