"""Private configuration for the complete search product.

Loading never creates directories, rewrites existing dotenv files, or returns
credentials. Physical GPU UUIDs, not mutable indexes, identify the four roles.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from ipaddress import IPv4Network
from pathlib import Path

from search.operations.heartbeat import settings as heartbeat_settings
from search.operations.shared import native_traces
from search.operations.shared.config_file import directory as _directory
from search.operations.shared.config_file import read_product_document
from search.operations.shared.config_file import (
    reject_symlinks as _no_symlinks,
)
from search.operations.shared.config_file import root_path as _root_path
from search.operations.shared.gpu_identity import GPU_UUID
from search.operations.shared.paths import paths_overlap, repository_root
from search.serialization import canonical_json
from search.transport.concurrency import CONCURRENCY_FIELD, AIConcurrency

ROOT = repository_root()
DEFAULT_SESSION_PROJECT = "depositar-search-sessions"
CONFIG_KEYS = frozenset(
    {
        "schema_version",
        "catalog_storage",
        "state_root",
        "api_model_root",
        "embedding_model_root",
        "reranker_model_root",
        "gpus",
        "cache_ttl_seconds",
    }
)


@dataclass(frozen=True)
class GPUConfig:
    scope: str
    planner: tuple[str, str]
    reranker: str

    def all_uuids(self) -> tuple[str, ...]:
        return (self.scope, *self.planner, self.reranker)


MODEL_ROLES = ("api", "embedding", "reranker")
MODEL_ROOT_KEYS = tuple(f"{role}_model_root" for role in MODEL_ROLES)


@dataclass(frozen=True)
class ModelDigests:
    api: str
    embedding: str
    reranker: str

    def to_dict(self) -> dict[str, str]:
        value = {role: getattr(self, role) for role in MODEL_ROLES}
        if any(
            type(digest) is not str
            or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            for digest in value.values()
        ):
            raise ValueError("product_model_digests_invalid")
        return value


def model_volume_name(digests: ModelDigests) -> str:
    digest = hashlib.sha256(canonical_json(digests.to_dict())).hexdigest()
    return "depositar-models-" + digest


_BRIDGE_RANGES = tuple(
    IPv4Network(network)
    for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def native_gateway_network(raw):
    if type(raw) is not str:
        raise ValueError("native_gateway_subnet_invalid")
    network = IPv4Network(raw)
    if network.prefixlen != 29 or not any(
        network.subnet_of(private) for private in _BRIDGE_RANGES
    ):
        raise ValueError("native_gateway_subnet_invalid")
    return network


@dataclass(frozen=True)
class NativePublicEntry:
    config_file: Path
    origin: str


@dataclass(frozen=True)
class ProductConfig:
    schema_version: int
    state_root: Path
    api_model_root: Path | None
    embedding_model_root: Path | None
    reranker_model_root: Path | None
    gpus: GPUConfig
    cache_ttl_seconds: int = 0
    catalog_storage: str = "docker-volume"
    model_digests: ModelDigests | None = None
    native_public_entry: NativePublicEntry | None = None
    trace_directory: Path | None = None
    model_volume: str | None = None
    heartbeat: heartbeat_settings.Heartbeat | None = None
    session_project: str = DEFAULT_SESSION_PROJECT
    ai_concurrency: AIConcurrency = AIConcurrency()

    def model_roots(self) -> dict[str, Path]:
        return (
            {}
            if self.model_volume is not None
            else {
                role: getattr(self, f"{role}_model_root")
                for role in MODEL_ROLES
            }
        )

    def to_dict(self) -> dict:
        if type(self.schema_version) is not int or self.schema_version != 2:
            raise ValueError("product_config_schema")
        if (
            type(self.catalog_storage) is not str
            or self.catalog_storage != "docker-volume"
        ):
            raise ValueError("product_catalog_storage_invalid")
        value = {
            "schema_version": self.schema_version,
            "catalog_storage": self.catalog_storage,
            "state_root": str(self.state_root),
            "gpus": {
                "scope": self.gpus.scope,
                "planner": list(self.gpus.planner),
                "reranker": self.gpus.reranker,
            },
            "cache_ttl_seconds": self.cache_ttl_seconds,
        }
        if concurrency := self.ai_concurrency.plan():
            value[CONCURRENCY_FIELD] = concurrency
        project = validate_session_project(self.session_project)
        if project != DEFAULT_SESSION_PROJECT:
            value["session_project"] = project
        if self.model_digests is not None:
            value["model_digests"] = self.model_digests.to_dict()
        if self.native_public_entry is not None:
            value["native_public_entry"] = str(
                self.native_public_entry.config_file
            )
        if self.trace_directory is not None:
            value[native_traces.FIELD] = str(self.trace_directory)
        if self.heartbeat is not None:
            value["heartbeat"] = self.heartbeat.to_dict()
        if self.model_volume is not None:
            _validate_model_volume(self.model_volume, self.model_digests)
            value["model_volume"] = self.model_volume
        else:
            value.update(
                {
                    f"{role}_model_root": str(path)
                    for role, path in self.model_roots().items()
                }
            )
        return value


def _validated_roots(
    value, *, repo_root: Path, home: Path, uid: int
) -> dict[str, Path]:
    roots = {
        name: _root_path(
            value[name], repo_root=repo_root, home=home, inspect=False
        )
        for name in ("state_root", *MODEL_ROOT_KEYS)
        if name in value
    }
    _check_root_overlap(roots)
    state = roots["state_root"]
    _no_symlinks(state)
    if state.exists():
        _directory(state, uid)
    else:
        # Only the final component may be absent. No implicit broad mkdir -p.
        _directory(state.parent, uid)
    return roots


def _check_root_overlap(roots):
    for index, path in enumerate(roots.values()):
        if any(
            paths_overlap(path, other)
            for other in list(roots.values())[:index]
        ):
            raise ValueError("product_roots_overlap")


def _gpu(raw) -> str:
    if type(raw) is not str or GPU_UUID.fullmatch(raw) is None:
        raise ValueError("product_gpu_uuid_invalid")
    return "GPU-" + raw[4:].lower()


def _model_digests(value) -> ModelDigests | None:
    if "model_digests" not in value:
        return None
    raw = value["model_digests"]
    if type(raw) is not dict or set(raw) != set(MODEL_ROLES):
        raise ValueError("product_model_digests_invalid")
    digests = ModelDigests(**raw)
    digests.to_dict()
    return digests


def _native_public_entry(value, *, repo_root, uid):
    if "native_public_entry" not in value:
        return None, ()
    from search.operations.deployment.public_entry.profile import (
        load_public_entry_config,
    )

    raw = value["native_public_entry"]
    if type(raw) is not str or not Path(raw).is_absolute():
        raise ValueError("product_native_public_entry_invalid")
    path = Path(raw)
    profile = load_public_entry_config(path, repo_root=repo_root, uid=uid)
    if profile.native_gateway_subnet is None:
        raise ValueError("product_native_public_entry_required")
    entry = NativePublicEntry(path, profile.public_origin)
    return entry, profile.input_paths(path)


def _trace_options(
    value, roots, protected, *, config_path, repo_root, home, uid
):
    if native_traces.FIELD not in value:
        return None
    raw = value[native_traces.FIELD]
    native_traces.source_path(raw)
    path = _root_path(raw, repo_root=repo_root, home=home)
    if config_path is not None:
        protected = (Path(os.path.normpath(config_path)), *protected)
    native_traces.require_separate(path, (*roots, *protected))
    try:
        _directory(path, uid)
    except OSError:
        raise ValueError("release_trace_directory_unavailable") from None
    return path


def _validate_model_volume(name, digests):
    if digests is None or name != model_volume_name(digests):
        raise ValueError("product_model_volume_invalid")


def validate_session_project(raw):
    """Validate a Compose name outside the other managed project namespace."""
    if (
        type(raw) is not str
        or re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", raw) is None
        or raw.startswith("depositar-ai-")
    ):
        raise ValueError("product_session_project_invalid")
    return raw


def _model_config(value):
    digests = _model_digests(value)
    if "model_volume" in value:
        _validate_model_volume(value["model_volume"], digests)
        fields = CONFIG_KEYS.difference(MODEL_ROOT_KEYS) | {
            "model_volume",
            "model_digests",
        }
    else:
        fields = CONFIG_KEYS | ({"model_digests"} & value.keys())
    optional = {
        "native_public_entry",
        native_traces.FIELD,
        "heartbeat",
        "session_project",
        CONCURRENCY_FIELD,
    }
    if value.keys() - optional != fields:
        raise ValueError("product_config_fields")
    return digests


def validate_config(
    value,
    *,
    repo_root: Path = ROOT,
    home: Path | None = None,
    uid: int | None = None,
    config_path: Path | None = None,
) -> ProductConfig:
    """Validate a parsed object without changing or reading model folders."""
    home = Path.home() if home is None else Path(home)
    uid = os.geteuid() if uid is None else uid
    repo_root = Path(repo_root).resolve()
    if type(value) is not dict:
        raise ValueError("product_config_fields")
    schema = value.get("schema_version")
    digests = _model_config(value)
    if type(schema) is not int or schema != 2:
        raise ValueError("product_config_schema")
    catalog_storage = value["catalog_storage"]
    if type(catalog_storage) is not str or catalog_storage != "docker-volume":
        raise ValueError("product_catalog_storage_invalid")
    ttl = value["cache_ttl_seconds"]
    if type(ttl) is not int or not 0 <= ttl <= 3600:
        raise ValueError("product_cache_ttl_invalid")
    raw_gpus = value["gpus"]
    if type(raw_gpus) is not dict or set(raw_gpus) != {
        "scope",
        "planner",
        "reranker",
    }:
        raise ValueError("product_gpu_fields")
    planner = raw_gpus["planner"]
    if type(planner) is not list or len(planner) != 2:
        raise ValueError("product_planner_requires_two_gpus")
    gpus = GPUConfig(
        _gpu(raw_gpus["scope"]),
        (_gpu(planner[0]), _gpu(planner[1])),
        _gpu(raw_gpus["reranker"]),
    )
    if len(set(gpus.all_uuids())) != 4:
        raise ValueError("product_gpus_overlap")
    roots = _validated_roots(
        value,
        repo_root=repo_root,
        home=home,
        uid=uid,
    )
    entry, entry_inputs = _native_public_entry(
        value, repo_root=repo_root, uid=uid
    )
    trace_directory = _trace_options(
        value,
        roots.values(),
        entry_inputs,
        config_path=config_path,
        repo_root=repo_root,
        home=home,
        uid=uid,
    )
    return ProductConfig(
        schema,
        **{**dict.fromkeys(MODEL_ROOT_KEYS), **roots},
        gpus=gpus,
        ai_concurrency=AIConcurrency.parse(value.get(CONCURRENCY_FIELD, {})),
        cache_ttl_seconds=ttl,
        native_public_entry=entry,
        catalog_storage=catalog_storage,
        trace_directory=trace_directory,
        model_digests=digests,
        model_volume=value.get("model_volume"),
        session_project=validate_session_project(
            value.get("session_project", DEFAULT_SESSION_PROJECT)
        ),
        heartbeat=(
            heartbeat_settings.parse(value["heartbeat"], home)
            if "heartbeat" in value
            else None
        ),
    )


def load_config(
    path: Path,
    *,
    repo_root: Path = ROOT,
    home: Path | None = None,
    uid: int | None = None,
) -> ProductConfig:
    """Load one operator-owned 0600 regular file, rejecting links and races."""
    path, value = read_product_document(path, uid=uid)
    return validate_config(
        value,
        repo_root=repo_root,
        home=home,
        uid=uid,
        config_path=path,
    )
