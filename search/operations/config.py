"""Private configuration for the complete search product.

Loading never creates directories, rewrites existing dotenv files, or returns
credentials. Physical GPU UUIDs, not mutable indexes, identify the four roles.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from ipaddress import IPv4Network
import json
import os
from pathlib import Path
import re
import stat

from search.transport.concurrency import AIConcurrency, CONCURRENCY_FIELD
from search.operations.shared import native_traces
from search.operations.heartbeat import settings as heartbeat_settings
from search.serialization import canonical_json


ROOT = Path(__file__).resolve().parents[2]
MAX_CONFIG_BYTES = 16 * 1024
DEFAULT_SESSION_PROJECT = "depositar-search-sessions"
_LOCAL_FILESYSTEMS = frozenset(
    {"bcachefs", "btrfs", "ext2", "ext3", "ext4", "f2fs", "xfs", "zfs"}
)
_MOUNT_ESCAPE = re.compile(r"\\([0-7]{3})")
GPU_UUID = re.compile(
    r"GPU-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z"
)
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
MODEL_VOLUME_NAME = re.compile(r"depositar-models-[0-9a-f]{64}\Z")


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
    subnet: str
    origin: str
    edge_secret_file: Path
    tls_directory: Path
    edge_tls_subnet: str | None = None
    ingress_subnet: IPv4Network | None = None
    state_root: Path | None = None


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
    trace_protected_inputs: tuple[Path, ...] = ()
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


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("product_config_duplicate_key")
        result[key] = value
    return result


def _no_symlinks(path: Path) -> None:
    for candidate in (path, *path.parents):
        if candidate.is_symlink():
            raise ValueError("product_path_symlink")


def _overlaps(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents


def _root_path(raw, *, repo_root: Path, home: Path, inspect=True) -> Path:
    if type(raw) is not str or not raw or any(c in raw for c in "\x00\r\n,"):
        raise ValueError("product_path_invalid")
    path = Path(raw)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("product_path_not_absolute")
    if path in (Path("/"), home) or _overlaps(path, repo_root):
        raise ValueError("product_path_not_dedicated")
    if inspect:
        _no_symlinks(path)
    return path


def _mounts():
    with open(
        "/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape"
    ) as stream:
        for line in stream:
            mount, filesystem = line.split(" - ", 1)
            yield (
                Path(
                    _MOUNT_ESCAPE.sub(
                        lambda match: chr(int(match[1], 8)), mount.split()[4]
                    )
                ),
                filesystem.split()[0],
            )


def require_local_storage(path, *, error_code, single_mount=False):
    """Check the Linux mount table without accessing the configured path."""
    mounts = list(_mounts())
    matching = [
        (len(mount.parts), filesystem)
        for mount, filesystem in mounts
        if mount == path or mount in path.parents
    ]
    depth = max((depth for depth, _ in matching), default=0)
    types = {filesystem for size, filesystem in matching if size == depth}
    if (
        not types
        or not types <= _LOCAL_FILESYSTEMS
        or (single_mount and any(path in mount.parents for mount, _ in mounts))
    ):
        raise ProductStorageError(error_code)


class ProductStorageError(ValueError):
    """A configured directory is outside supported local persistent storage."""


def _directory(path: Path, uid: int, *, private: bool) -> None:
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid not in ({uid} if private else {0, uid})
        or info.st_mode & 0o022
        or (private and stat.S_IMODE(info.st_mode) != 0o700)
    ):
        raise ValueError("product_directory_unsafe")


def _validated_roots(
    value, *, repo_root: Path, home: Path, uid: int, inspect_models: bool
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
        _directory(state, uid, private=True)
    else:
        # Only the final component may be absent. No implicit broad mkdir -p.
        _directory(state.parent, uid, private=True)
    if inspect_models:
        for name in MODEL_ROOT_KEYS:
            if name not in roots:
                continue
            path = roots[name]
            if "model_digests" in value:
                require_local_storage(
                    path, error_code="product_model_cache_storage_not_local"
                )
            _no_symlinks(path)
            _directory(path, uid, private=False)
    return roots


def _check_root_overlap(roots):
    for index, path in enumerate(roots.values()):
        if any(
            _overlaps(path, other) for other in list(roots.values())[:index]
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


def _native_public_entry(value, *, repo_root, uid, inspect_tls):
    if "native_public_entry" not in value:
        return None, ()
    from search.operations.deployment.public_entry.profile import (
        load_public_entry_config,
    )

    raw = value["native_public_entry"]
    if type(raw) is not str or not Path(raw).is_absolute():
        raise ValueError("product_native_public_entry_invalid")
    path = Path(raw)
    profile = load_public_entry_config(
        path, repo_root=repo_root, uid=uid, inspect_tls=inspect_tls
    )
    if profile.native_gateway_subnet is None:
        raise ValueError("product_native_public_entry_required")
    entry = NativePublicEntry(
        path,
        profile.native_gateway_subnet,
        profile.public_origin,
        profile.edge_secret_file,
        profile.native_gateway_tls,
        profile.edge_tls_subnet,
        profile.publishing_subnet(),
        state_root=profile.state_root,
    )
    return entry, profile.input_paths(path)


def _trace_options(
    value, roots, protected, *, config_path, repo_root, home, uid
):
    if native_traces.FIELD not in value:
        return None, ()
    raw = value[native_traces.FIELD]
    native_traces.source_path(raw)
    path = _root_path(raw, repo_root=repo_root, home=home)
    if config_path is not None:
        protected = (Path(os.path.normpath(config_path)), *protected)
    native_traces.require_separate(path, (*roots, *protected))
    try:
        _directory(path, uid, private=True)
    except OSError:
        raise ValueError("release_trace_directory_unavailable") from None
    return path, protected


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
    inspect_models: bool = True,
    inspect_tls: bool = True,
    config_path: Path | None = None,
) -> ProductConfig:
    """Validate a parsed object and existing roots without changing them."""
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
        inspect_models=inspect_models,
    )
    entry, entry_inputs = _native_public_entry(
        value, repo_root=repo_root, uid=uid, inspect_tls=inspect_tls
    )
    trace_directory, trace_inputs = _trace_options(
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
        trace_protected_inputs=trace_inputs,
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
    inspect_models: bool = True,
    inspect_tls: bool = True,
) -> ProductConfig:
    """Load one operator-owned 0600 regular file, rejecting links and races."""
    uid = os.geteuid() if uid is None else uid
    path = Path(path).absolute()
    _no_symlinks(path)
    fd = os.open(
        path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    )
    try:
        before = os.fstat(fd)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != uid
            or before.st_nlink != 1
            or stat.S_IMODE(before.st_mode) != 0o600
            or not 1 <= before.st_size <= MAX_CONFIG_BYTES
        ):
            raise ValueError("product_config_file_unsafe")
        raw = os.read(fd, MAX_CONFIG_BYTES + 1)
        after = os.fstat(fd)
        fields = (
            "st_dev",
            "st_ino",
            "st_mode",
            "st_uid",
            "st_gid",
            "st_nlink",
            "st_size",
            "st_mtime_ns",
            "st_ctime_ns",
        )
        if len(raw) != before.st_size or any(
            getattr(before, field) != getattr(after, field) for field in fields
        ):
            raise ValueError("product_config_changed")
    finally:
        os.close(fd)
    try:
        value = json.loads(raw, object_pairs_hook=_strict_object)
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("product_config_json_invalid") from error
    return validate_config(
        value,
        repo_root=repo_root,
        home=home,
        uid=uid,
        inspect_models=inspect_models,
        inspect_tls=inspect_tls,
        config_path=path,
    )


def validate_gpu_inventory(config: ProductConfig, inventory: str) -> None:
    """Require all four UUIDs in strict nvidia-smi ``UUID,index`` records."""
    available = set()
    indexes = set()
    for line in inventory.splitlines():
        if not line.strip():
            continue
        fields = [part.strip() for part in line.split(",")]
        if len(fields) != 2 or not re.fullmatch(r"0|[1-9][0-9]*", fields[1]):
            raise ValueError("product_gpu_inventory_invalid")
        identifier = _gpu(fields[0])
        if identifier in available or fields[1] in indexes:
            raise ValueError("product_gpu_inventory_duplicate")
        available.add(identifier)
        indexes.add(fields[1])
    if not set(config.gpus.all_uuids()) <= available:
        raise ValueError("product_gpu_missing")
