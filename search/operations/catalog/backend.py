"""Prepare an isolated CPU catalog slot; never start or switch a live service.

Bootstrap material and the Compose policy are sealed from an exact Git
revision.
No research recovery file or host-specific image ID is accepted. Bootstrap may
use an isolated password-hash helper, but the retrieval services are not
started.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
import types
from typing import Any, NamedTuple

from search.catalog import embedding
from search.catalog.build import storage as build_storage
from search.catalog.bundle import CatalogBundle
from search.operations import model_mount, model_volume
from search.operations.catalog import commands, policy
from search.operations.config import ProductConfig, validate_config
from search.operations.metadata import source as metadata_source, storage
from search.operations.shared import private_io, source_identity


PROJECT = re.compile(r"depositar-ai-catalog-[0-9a-f]{12}-[0-9a-f]{12}\Z")
REVISION = re.compile(r"[0-9a-f]{40}\Z")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
HASH_IMAGE_PREFIX = "depositar-opensearch-search-hash:"
APPROVED_OPENSEARCH_BASE = (
    "ghcr.io/codelibs/fess-opensearch:3.10.1@sha256:"
    "d8475fc8e0169c7a266ecd2c8602cee853d44d4f0576a310ae57bd0c453e8a6f"
)
MAX_SLOTS = 16
DICTIONARY_ROOT = "deploy/config/opensearch/dictionary/"
STAGED_FILES = (
    "deploy/config/opensearch/dictionary/mapping.txt",
    "deploy/config/opensearch/dictionary/synonym.txt",
    "deploy/config/opensearch/dictionary/en/stopwords.txt",
    "deploy/config/opensearch/dictionary/en/protwords.txt",
    "deploy/config/opensearch/dictionary/en/stemmer_override.txt",
    "deploy/config/opensearch/dictionary/ja/mapping.txt",
    "deploy/config/opensearch/dictionary/SHA256SUMS",
    "scripts/bootstrap-catalog.sh",
    "scripts/search-lib.sh",
    "scripts/read_env.py",
    "scripts/search_model_source.py",
    "deploy/env/catalog.env.example",
    "deploy/config/opensearch/opensearch.yml",
    "deploy/config/opensearch/internal_users.yml.in",
    "deploy/config/opensearch/roles.yml",
    "deploy/config/opensearch/roles_mapping.yml",
    "deploy/compose/compose.catalog.yaml",
    "scripts/validate_catalog_compose.py",
)
DICTIONARY_FILES = tuple(
    path
    for path in STAGED_FILES
    if path.startswith(DICTIONARY_ROOT) and path.endswith(".txt")
)
DICTIONARIES = tuple(
    path.removeprefix(DICTIONARY_ROOT) for path in DICTIONARY_FILES
)

BUILD_FILES = (
    "deploy/docker/opensearch/Dockerfile",
    "deploy/docker/opensearch/.dockerignore",
    "deploy/docker/opensearch/opensearch_healthcheck.py",
)

# These bytes determine the persisted documents, chunks, vectors, projection
# and access policy. App/UI/gateway commits do not change this recipe. Keep the
# original catalog revision on plans, images and journals when reusing data.
DATA_FILES = (
    "search/catalog/spatial.py",
    "search/catalog/geo_data/boundaries-0.json.gz.b85",
    "search/catalog/geo_data/regions.json",
    "search/catalog/geo_data/areas.json",
    "search/catalog/build/__init__.py",
    "search/catalog/build/__main__.py",
    "search/catalog/build/builder.py",
    "search/catalog/build/cli.py",
    "search/catalog/build/codec.py",
    "search/catalog/build/identity.py",
    "search/catalog/build/normalize.py",
    "search/catalog/regions.py",
    "search/catalog/region_data/places.tsv",
    "search/catalog/build/policy.py",
    "search/catalog/build/snapshot.py",
    "search/catalog/build/storage.py",
    "search/__init__.py",
    "search/serialization.py",
    "search/operations/__init__.py",
    "search/operations/shared/__init__.py",
    "search/catalog/__init__.py",
    "search/catalog/errors.py",
    "search/catalog/policy.py",
    "search/catalog/codec.py",
    "search/catalog/bundle.py",
    "search/catalog/formats.py",
    "search/catalog/metadata.py",
    "search/catalog/resources.py",
    "search/operations/shared/private_io.py",
    "search/operations/metadata/source.py",
    "search/operations/metadata/storage.py",
    "search/operations/catalog/backend.py",
    "search/operations/catalog/vectors.py",
    "search/operations/catalog/writer.py",
    "search/operations/catalog/schema.py",
    "search/operations/catalog/chunk_boundary.py",
    "search/operations/catalog/chunk_unicode.txt",
    "search/operations/catalog/transport.py",
    "search/transport/http.py",
    "search/catalog/embedding.py",
    "search/catalog/index_name.py",
    "search/operations/catalog/projection.py",
    "search/operations/catalog/chunks.py",
    "search/operations/catalog/connection.py",
    "search/operations/catalog/reuse.py",
    "search/operations/catalog/access.py",
    "search/planning/index_filters.py",
    "search/planning/predicates.py",
)
SECRET_NAMES = ("opensearch_admin_password",)
LEGACY_SECRET_NAMES = (
    *SECRET_NAMES,
    "fess_opensearch_password",
    "fess_app_cipher_key",
    "fess_initial_admin_password",
)
SECURITY_FILES = (
    "opensearch.yml",
    "root-ca.pem",
    "node.pem",
    "node-key.pem",
    "internal_users.yml",
    "roles.yml",
    "roles_mapping.yml",
)
MAX_SECURITY_BYTES = 64 * 1024


class IncompatibleCatalog(commands.BackendError):
    """An intact catalog belongs to a different data recipe: a cache miss."""


def validate_compatibility(plan, *, repo_root, revision, runner=None):
    """Bind an older catalog to current committed data-producing bytes.

    This grants source compatibility only. Loading the sealed plan and proving
    the actual images, runtime, inventory and ACL remain separate requirements.
    Missing Git history is an error, never permission to trust old labels.

    :return: ``None`` for the same revision; otherwise the compared inputs
        with their comparison mode and SHA-256 of the compared bytes.
    """
    origin = plan.get("revision") if type(plan) is dict else None
    if (
        type(origin) is not str
        or REVISION.fullmatch(origin) is None
        or type(revision) is not str
        or REVISION.fullmatch(revision) is None
    ):
        raise commands.BackendError(
            "catalog compatibility revision is invalid"
        )
    if origin == revision:
        return None
    runner = commands.default_runner(repo_root) if runner is None else runner
    inputs = []
    # A readable tree may predate a newly required recipe input. That is an
    # incompatible recipe, unlike missing Git history or an unreadable blob.
    original_paths = set(
        commands.command_output(
            runner,
            [
                "git",
                "-C",
                str(repo_root),
                "ls-tree",
                "-r",
                "-z",
                "--name-only",
                origin,
            ],
        ).split("\0")
    )
    for relative in (*STAGED_FILES, *BUILD_FILES, *DATA_FILES):
        current = _source_bytes(Path(repo_root) / relative)
        committed = commands.command_output(
            runner,
            ["git", "-C", str(repo_root), "show", revision + ":" + relative],
        ).encode("utf-8")
        if current != committed:
            raise commands.BackendError(
                "commit catalog compatibility source changes first"
            )
        if relative not in original_paths:
            raise IncompatibleCatalog(
                "catalog data recipe changed; rebuild required"
            )
        original = commands.command_output(
            runner,
            ["git", "-C", str(repo_root), "show", origin + ":" + relative],
        ).encode("utf-8")
        if original != committed:
            raise IncompatibleCatalog(
                "catalog data recipe changed; rebuild required"
            )
        inputs.append(
            {
                "path": relative,
                "mode": "bytes",
                "sha256": hashlib.sha256(committed).hexdigest(),
            }
        )
    return {"from_revision": origin, "to_revision": revision, "inputs": inputs}


def _compatible_slot(
    catalogs_fd,
    catalog,
    bundle_path,
    manifest_sha256,
    *,
    repo_root,
    revision,
    runner,
):
    """Find retained data without changing provenance or probing Docker."""
    names = os.listdir(catalogs_fd)
    if len(names) > MAX_SLOTS:
        raise commands.BackendError("catalog slot limit exceeded")
    bundle_id = catalog.bundle_id
    if bundle_id[:12] + "-" + revision[:12] in names:
        return revision
    for name in sorted(names):
        if re.fullmatch(bundle_id[:12] + r"-[0-9a-f]{12}", name) is None:
            continue
        descriptor = storage.private_directory(catalogs_fd, name)
        try:
            entries = os.listdir(descriptor)
            if "failure.json" in entries or "plan.json" not in entries:
                continue
            plan = storage.read_record(descriptor, "plan.json")
            # A prefix match is only a lookup hint; the full bundle/manifest
            # and every sealed path are authenticated by _prepare_or_load
            # below.
            if (
                type(plan) is not dict
                or type(plan.get("revision")) is not str
                or REVISION.fullmatch(plan["revision"]) is None
                or name != bundle_id[:12] + "-" + plan["revision"][:12]
            ):
                raise commands.BackendError(
                    "existing catalog plan identity mismatch"
                )
            if (
                plan.get("bundle_path") != str(bundle_path)
                or plan.get("manifest_sha256") != manifest_sha256
                or plan.get("document_count") != len(catalog.documents)
                or "runtime.json" not in entries
                or not _completed_slot_hint(descriptor, len(catalog.documents))
            ):
                continue
            try:
                validate_compatibility(
                    plan, repo_root=repo_root, revision=revision, runner=runner
                )
            except IncompatibleCatalog:
                continue
            return plan["revision"]
        finally:
            os.close(descriptor)
    return revision


def _completed_slot_hint(work_fd, count):
    """Select completed direct builds; the vector gate proves every byte."""
    try:
        record = storage.read_record(work_fd, "catalog-build.json")
    except FileNotFoundError:
        return False
    return (
        record.get("status") == "vectors-complete"
        and record.get("done_count") == count
        and record.get("pending_count") == 0
    )


def _sealed_sources(repo_root, revision, runner):
    sources = {}
    for relative in (*STAGED_FILES, *BUILD_FILES):
        path = storage.real_path(repo_root / relative)
        current = _source_bytes(path)
        committed = commands.command_output(
            runner,
            ["git", "-C", str(repo_root), "show", revision + ":" + relative],
        ).encode("utf-8")
        if current != committed:
            raise commands.BackendError(
                "commit catalog preparation source changes before deployment"
            )
        sources[relative] = committed
    return sources


def _source_bytes(path):
    """Pin repository files before inspection; root-owned files are valid."""
    parent_fd = build_storage._open_directory_chain(
        str(path.parent), "repository source"
    )
    fd = None
    try:
        fd = os.open(
            path.name,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=parent_fd,
        )
        before = os.fstat(fd)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_nlink != 1
            or before.st_uid not in {0, os.geteuid()}
            or before.st_mode & 0o022
            or not 0 <= before.st_size <= commands.MAX_OUTPUT_BYTES
        ):
            raise commands.BackendError("unsafe repository source file")
        chunks, size = [], 0
        while True:
            chunk = os.read(
                fd, min(65536, commands.MAX_OUTPUT_BYTES + 1 - size)
            )
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if size > commands.MAX_OUTPUT_BYTES:
                raise commands.BackendError(
                    "repository source exceeds its byte limit"
                )
        after = os.fstat(fd)
        current = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
        if (
            size != before.st_size
            or not storage.same_file(before, after)
            or not storage.same_file(after, current)
        ):
            raise commands.BackendError(
                "repository source changed while being read"
            )
        return b"".join(chunks)
    finally:
        if fd is not None:
            os.close(fd)
        os.close(parent_fd)


def _check_slot_network(config, project):
    networks = config.get("networks")
    network = (
        networks.get("search_backend") if type(networks) is dict else None
    )
    if (
        type(networks) is not dict
        or set(networks) != {"search_backend"}
        or type(network) is not dict
        or not {"name", "internal"} <= set(network)
        or not set(network) <= {"name", "internal", "attachable", "ipam"}
        or network.get("name") != project + "_search_backend"
        or network.get("internal") is not True
        or ("attachable" in network and network["attachable"] is not False)
        or ("ipam" in network and network["ipam"] != {})
    ):
        raise commands.BackendError(
            "catalog slot network must be unique, internal and non-external"
        )


def _sealed_policy_module(repo_root, policy_source, sealed_build_root):
    module = types.ModuleType("depositar_sealed_catalog_policy")
    module.__file__ = str(repo_root / "scripts/validate_catalog_compose.py")
    exec(compile(policy_source, module.__file__, "exec"), module.__dict__)
    if sealed_build_root is not None:
        # Retained Compose records refer to the original source checkout.
        # This is metadata only: actual builds use our sealed minimal context,
        # and startup uses immutable images with --no-build. Never rewrite the
        # existing Compose or treat this path as the current source authority.
        if (
            type(sealed_build_root) is not str
            or not Path(sealed_build_root).is_absolute()
            or ".." in Path(sealed_build_root).parts
            or str(Path(sealed_build_root)) != sealed_build_root
        ):
            raise commands.BackendError("sealed catalog build root is invalid")
        module.PROJECT_ROOT = Path(sealed_build_root)
    return module


def _check_service_isolation(service, *, data_root, uid, gid):
    if (
        service.get("ports")
        or service.get("privileged")
        or service.get("user") != f"{uid}:{gid}"
        or service.get("deploy", {})
        .get("resources", {})
        .get("reservations", {})
        .get("devices")
        or service.get("devices")
        or service.get("gpus")
    ):
        raise commands.BackendError(
            "catalog slot must remain CPU-only, non-root and unpublished"
        )
    for mount in service.get("volumes", []):
        if mount["type"] == "volume":
            # The closed policy binds the index and embedding volumes.
            continue
        if data_root not in Path(mount["source"]).parents:
            raise commands.BackendError(
                "catalog slot mount escapes its isolated data root"
            )


def validate_compose(
    config,
    *,
    repo_root,
    data_root,
    project,
    uid,
    gid,
    policy_source,
    sealed_build_root=None,
):
    """Validate sealed catalog policy and the isolated slot source paths."""
    if PROJECT.fullmatch(project) is None or config.get("name") != project:
        raise commands.BackendError("catalog slot project identity mismatch")
    _check_slot_network(config, project)
    module = _sealed_policy_module(repo_root, policy_source, sealed_build_root)
    module.validate(config)
    for service in config["services"].values():
        _check_service_isolation(
            service, data_root=data_root, uid=uid, gid=gid
        )
    if str(
        module.derive_catalog_root(config["services"]["opensearch-search"])
    ) != str(data_root):
        raise commands.BackendError("catalog slot data root changed")
    for secret in config.get("secrets", {}).values():
        if data_root not in Path(secret["file"]).parents:
            raise commands.BackendError(
                "catalog slot secret points outside its isolated data root"
            )


def _write_file(path, content):
    storage.real_path(path)
    parent, missing = path.parent, []
    while not parent.exists():
        missing.append(parent.name)
        parent = parent.parent
    parent_fd = private_io.open_directory(parent)
    try:
        for name in reversed(missing):
            child = private_io.open_child_directory(
                parent_fd, name, create=True
            )
            os.close(parent_fd)
            parent_fd = child
        fd = os.open(
            path.name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=parent_fd,
        )
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)


def _staged_bytes(tooling, relative):
    fd = private_io.open_directory(tooling)
    try:
        parts = Path(relative).parts
        for name in parts[:-1]:
            child = storage.private_directory(fd, name)
            os.close(fd)
            fd = child
        return private_io.read_file(
            fd,
            parts[-1],
            mode=0o600,
            max_bytes=commands.MAX_OUTPUT_BYTES,
            allow_empty=relative in DICTIONARY_FILES,
        )
    finally:
        os.close(fd)


def _verify_staged_sources(tooling, sources):
    for name in sources:
        if _staged_bytes(tooling, name) != sources[name]:
            raise commands.BackendError("sealed bootstrap source changed")


def _build_hash_image(tooling, sources, revision, runner):
    """Build the reviewed sealed OpenSearch context, never from host IDs."""
    _verify_staged_sources(tooling, sources)
    image = HASH_IMAGE_PREFIX + revision
    context = tooling / "deploy/docker/opensearch"
    commands.command_output(
        runner,
        [
            "docker",
            "build",
            "--network=none",
            "--pull=false",
            "--label",
            "org.opencontainers.image.revision=" + revision,
            "--build-arg",
            "OPENSEARCH_BASE_IMAGE=" + APPROVED_OPENSEARCH_BASE,
            "--tag",
            image,
            "--file",
            str(context / "Dockerfile"),
            str(context),
        ],
        timeout=300,
    )
    inspected = commands.command_output(
        runner,
        [
            "docker",
            "image",
            "inspect",
            "--format",
            '{"id":{{json .Id}},"revision":{{json (index .Config.Labels '
            '"org.opencontainers.image.revision")}}}',
            image,
        ],
    )
    metadata = metadata_source.strict_json(inspected.encode("utf-8"))
    if (
        type(metadata) is not dict
        or set(metadata) != {"id", "revision"}
        or metadata.get("revision") != revision
        or type(metadata.get("id")) is not str
        or IMAGE_ID.fullmatch(metadata["id"]) is None
    ):
        raise commands.BackendError("password-hash image provenance mismatch")
    _verify_staged_sources(tooling, sources)
    return image, metadata["id"]


def _environment(template, *, data_root, config, uid, gid, project):
    if PROJECT.fullmatch(project) is None:
        raise commands.BackendError(
            "bootstrap project must be a qualified catalog slot"
        )
    replacements = {
        "COMPOSE_PROJECT_NAME": project,
        "SEARCH_CATALOG_DATA_ROOT": str(data_root),
        "SEARCH_CATALOG_STORAGE_ALLOWED_ROOT": str(config.state_root),
        "SEARCH_CATALOG_STORAGE_REQUIRED_FS_TYPES": "",
        "SEARCH_CATALOG_RUNTIME_UID": str(uid),
        "SEARCH_CATALOG_RUNTIME_GID": str(gid),
        "SEARCH_CATALOG_MODEL_SOURCE": (
            str(config.embedding_model_root)
            if config.model_volume is None
            else ""
        ),
    }
    found = set()
    lines = []
    for line in template.decode("utf-8").splitlines():
        key = line.split("=", 1)[0]
        if key in replacements:
            if key in found:
                raise commands.BackendError(
                    "duplicate generated bootstrap setting"
                )
            found.add(key)
            line = key + "=" + replacements[key]
        lines.append(line)
    if found != set(replacements):
        raise commands.BackendError(
            "bootstrap template is missing a required setting"
        )
    if any(
        re.search(r"[\s$`,'\"\\]", value) for value in replacements.values()
    ):
        raise commands.BackendError(
            "bootstrap paths contain unsupported characters"
        )
    return ("\n".join(lines) + "\n").encode("utf-8")


def security_material_digest(data_root, *, legacy=False):
    """Seal actual small credential/config bytes, exposing one aggregate only.

    Bootstrap establishes certificate/hash validity. This read-only baseline
    detects valid-shaped secret replacement with an unchanged manifest. Model
    blobs and mutable index/dictionary files are deliberately excluded.
    """
    descriptors = []
    try:
        root_fd = private_io.open_directory(data_root)
        descriptors.append(root_fd)
        secret_fd = private_io.open_child_directory(root_fd, "secrets")
        descriptors.append(secret_fd)
        search_fd = private_io.open_child_directory(root_fd, "opensearch")
        descriptors.append(search_fd)
        config_fd = private_io.open_child_directory(search_fd, "config")
        descriptors.append(config_fd)
        names = LEGACY_SECRET_NAMES if legacy else SECRET_NAMES
        if set(os.listdir(secret_fd)) != set(names) or set(
            os.listdir(config_fd)
        ) != {*SECURITY_FILES, "security-material.sha256"}:
            raise commands.BackendError(
                "catalog security material inventory changed"
            )
        entries = [
            (secret_fd, "secrets/" + name, name, 0o600, 65) for name in names
        ]
        entries.extend(
            (
                config_fd,
                "opensearch/config/" + name,
                name,
                0o400,
                MAX_SECURITY_BYTES,
            )
            for name in SECURITY_FILES
        )
        entries.append(
            (
                config_fd,
                "opensearch/config/security-material.sha256",
                "security-material.sha256",
                0o600,
                MAX_SECURITY_BYTES,
            )
        )
        fingerprints = {}
        for fd, relative, name, mode, limit in entries:
            raw = private_io.read_file(fd, name, mode=mode, max_bytes=limit)
            fingerprints[relative] = hashlib.sha256(raw).hexdigest()
        for fd, relative, name, mode, limit in entries:
            raw = private_io.read_file(fd, name, mode=mode, max_bytes=limit)
            if hashlib.sha256(raw).hexdigest() != fingerprints[relative]:
                raise commands.BackendError(
                    "catalog security material changed while reading"
                )
        private_io.verify_directory(root_fd, data_root)
        private_io.verify_directory(secret_fd, data_root / "secrets")
        private_io.verify_directory(search_fd, data_root / "opensearch")
        private_io.verify_directory(config_fd, data_root / "opensearch/config")
        return hashlib.sha256(
            private_io.canonical({"schema_version": 1, "files": fingerprints})
        ).hexdigest()
    except (OSError, ValueError) as error:
        raise commands.BackendError(
            "catalog security material is unsafe or changed"
        ) from error
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


class _Slot(NamedTuple):
    """One sealed slot's names, paths, identity and verified inputs."""

    config: ProductConfig
    repo_root: Path
    runner: Any
    sources: dict
    revision: str
    project: str
    work_name: str
    work_root: Path
    identity: dict

    @property
    def data_root(self):
        return self.work_root / "data"

    @property
    def tooling(self):
        return self.work_root / "tooling"

    @property
    def catalogs_root(self):
        return self.config.state_root / "catalogs"


def _checked_request(config, repo_root, revision):
    if (
        not isinstance(config, ProductConfig)
        or not isinstance(revision, str)
        or REVISION.fullmatch(revision) is None
    ):
        raise commands.BackendError(
            "invalid product configuration or source revision"
        )
    repo_root = storage.real_path(repo_root)
    config = validate_config(config.to_dict(), repo_root=repo_root)
    if os.geteuid() == 0 or os.getegid() == 0:
        raise commands.BackendError(
            "catalog preparation requires the non-root product operator"
        )
    return config, repo_root


def _slot_revision(
    config,
    catalog,
    *,
    bundle_path,
    manifest_sha256,
    repo_root,
    revision,
    runner,
    catalog_revision,
):
    """Return the catalog revision a new or retained slot is keyed by."""
    if catalog_revision is not None:
        validate_compatibility(
            {"revision": catalog_revision},
            repo_root=repo_root,
            revision=revision,
            runner=runner,
        )
        return catalog_revision
    state = private_io.open_directory(config.state_root)
    catalogs = None
    try:
        try:
            catalogs = storage.private_directory(state, "catalogs")
        except FileNotFoundError:
            pass
        else:
            revision = _compatible_slot(
                catalogs,
                catalog,
                bundle_path,
                manifest_sha256,
                repo_root=repo_root,
                revision=revision,
                runner=runner,
            )
        private_io.verify_directory(state, config.state_root)
    finally:
        if catalogs is not None:
            os.close(catalogs)
        os.close(state)
    return revision


def _slot_layout(
    config,
    catalog,
    *,
    bundle_path,
    manifest_sha256,
    repo_root,
    revision,
    runner,
    sources,
):
    work_name = catalog.bundle_id[:12] + "-" + revision[:12]
    project = "depositar-ai-catalog-" + work_name
    work_root = config.state_root / "catalogs" / work_name
    identity = {
        "schema_version": 1,
        "project": project,
        "work_root": str(work_root),
        "data_root": str(work_root / "data"),
        "tooling_root": str(work_root / "tooling"),
        "compose_file": str(work_root / "compose.json"),
        "bundle_path": str(bundle_path),
        "manifest_sha256": manifest_sha256,
        "revision": revision,
        "document_count": len(catalog.documents),
        "status": "prepared",
        "source_sha256": {
            name: hashlib.sha256(raw).hexdigest()
            for name, raw in sources.items()
        },
    }
    return _Slot(
        config,
        repo_root,
        runner,
        sources,
        revision,
        project,
        work_name,
        work_root,
        identity,
    )


def verify_dictionaries(data, source_hashes):
    root = data / "opensearch" / "dictionary"
    for name in DICTIONARIES:
        relative = Path(name)
        fd = private_io.open_directory(root / relative.parent)
        try:
            raw = private_io.read_file(
                fd,
                relative.name,
                mode=0o400,
                max_bytes=MAX_SECURITY_BYTES,
                allow_empty=True,
            )
            private_io.verify_directory(fd, root / relative.parent)
        finally:
            os.close(fd)
        if (
            hashlib.sha256(raw).hexdigest()
            != source_hashes[DICTIONARY_ROOT + name]
        ):
            raise commands.BackendError("sealed catalog dictionary changed")


def _open_catalogs(state_fd, allow_create):
    try:
        return storage.private_directory(state_fd, "catalogs")
    except FileNotFoundError:
        if not allow_create:
            raise commands.BackendError(
                "catalog must be prepared before it can be loaded"
            ) from None
        return storage.private_directory(state_fd, "catalogs", create=True)


def _slot_environment(slot):
    return _environment(
        slot.sources["deploy/env/catalog.env.example"],
        data_root=slot.data_root,
        config=slot.config,
        uid=os.geteuid(),
        gid=os.getegid(),
        project=slot.project,
    )


def _compose_digest(compose):
    return hashlib.sha256(
        metadata_source.canonical(compose) + b"\n"
    ).hexdigest()


def _validate_slot_compose(slot, compose, **options):
    validate_compose(
        compose,
        repo_root=slot.repo_root,
        data_root=slot.data_root,
        project=slot.project,
        uid=os.geteuid(),
        gid=os.getegid(),
        policy_source=slot.sources["scripts/validate_catalog_compose.py"],
        **options,
    )
    mount = compose["services"]["ollama-embedding"]["volumes"][0]
    if embedding.catalog_manifest(compose) != embedding.configured_manifest(
        slot.config
    ):
        raise commands.BackendError("catalog embedding manifest pin changed")
    if slot.config.model_volume is not None:
        expected = model_mount.compose_mount(
            slot.config.model_volume, "embedding", "/models"
        )
        if mount != expected:
            raise commands.BackendError("catalog model volume binding changed")
        model_volume.admit(slot.config, action="embedding-pins")
    elif mount["type"] != "bind":
        raise commands.BackendError("catalog model source binding changed")


def _verify_slot_directories(slot, state_fd, catalogs_fd, work_fd):
    private_io.verify_directory(state_fd, slot.config.state_root)
    private_io.verify_directory(catalogs_fd, slot.catalogs_root)
    private_io.verify_directory(work_fd, slot.work_root)


def _read_matching_plan(slot, work_fd):
    if "failure.json" in os.listdir(work_fd):
        raise commands.BackendError(
            "catalog slot is quarantined; inspect it before reuse"
        )
    plan = storage.read_record(work_fd, "plan.json")
    identity = slot.identity
    if (
        type(plan) is not dict
        or set(plan)
        != {*identity, "compose_sha256", "security_material_sha256"}
        or type(plan.get("schema_version")) is not int
        or type(plan.get("document_count")) is not int
        or any(plan.get(key) != value for key, value in identity.items())
    ):
        raise commands.BackendError("existing catalog plan identity mismatch")
    return plan


def _verify_existing_slot(slot, state_fd, catalogs_fd, *, legacy=False):
    """Reverify a retained slot read-only; never write, build or bootstrap."""
    work_fd = storage.private_directory(catalogs_fd, slot.work_name)
    try:
        plan = _read_matching_plan(slot, work_fd)
        data_fd = private_io.open_directory(slot.data_root)
        os.close(data_fd)
        if plan.get("security_material_sha256") != security_material_digest(
            slot.data_root, legacy=legacy
        ):
            raise commands.BackendError(
                "sealed catalog security material digest mismatch"
            )
        compose = storage.read_record(work_fd, "compose.json")
        if _compose_digest(compose) != plan.get("compose_sha256"):
            raise commands.BackendError(
                "sealed catalog Compose digest mismatch"
            )
        _validate_slot_compose(
            slot,
            compose,
            sealed_build_root=str(
                Path(
                    compose["services"]["opensearch-search"]["build"][
                        "context"
                    ]
                ).parents[2]
            ),
        )
        _verify_staged_sources(slot.tooling, slot.sources)
        if not legacy:
            verify_dictionaries(slot.data_root, plan["source_sha256"])
        expected_environment = _slot_environment(slot)
        if _staged_bytes(slot.tooling, ".env.catalog") != expected_environment:
            raise commands.BackendError("sealed bootstrap environment changed")
        _verify_slot_directories(slot, state_fd, catalogs_fd, work_fd)
        return plan
    finally:
        os.close(work_fd)


def _stage_tooling(slot, work_fd):
    tooling_fd = storage.private_directory(work_fd, "tooling", create=True)
    os.close(tooling_fd)
    for name in (*STAGED_FILES, *BUILD_FILES):
        _write_file(slot.tooling / name, slot.sources[name])
    _write_file(slot.tooling / ".env.catalog", _slot_environment(slot))


def _build_helper_image(slot, work_fd):
    hash_image, hash_image_id = _build_hash_image(
        slot.tooling, slot.sources, slot.revision, slot.runner
    )
    storage.write_record(
        work_fd,
        "hash-image.json",
        {
            "image_id": hash_image_id,
            "reference": hash_image,
            "revision": slot.revision,
            "sources": {
                name: hashlib.sha256(slot.sources[name]).hexdigest()
                for name in BUILD_FILES
                if name.startswith("deploy/docker/opensearch/")
            },
            "base": APPROVED_OPENSEARCH_BASE,
        },
    )
    return hash_image, hash_image_id


def _bootstrap_slot(slot, hash_image, hash_image_id):
    options = (
        ["--external-model-volume"]
        if slot.config.model_volume is not None
        else []
    )
    commands.command_output(
        slot.runner,
        [
            "bash",
            "--noprofile",
            "--norc",
            str(slot.tooling / "scripts/bootstrap-catalog.sh"),
            "--isolated-project",
            slot.project,
            "--hash-image",
            hash_image,
            "--hash-image-id",
            hash_image_id,
            *options,
        ],
        timeout=900,
    )
    data_fd = private_io.open_directory(slot.data_root)
    os.close(data_fd)


def _render_compose(slot):
    rendered = commands.command_output(
        slot.runner,
        [
            "docker",
            "compose",
            "--project-name",
            slot.project,
            "--project-directory",
            str(slot.repo_root / "deploy/compose"),
            "--env-file",
            str(slot.tooling / ".env.catalog"),
            "-f",
            str(slot.tooling / "deploy/compose/compose.catalog.yaml"),
            "config",
            "--format",
            "json",
        ],
    )
    compose = metadata_source.strict_json(rendered.encode("utf-8"))
    name = slot.config.model_volume
    if name is not None:
        compose["volumes"].update(model_mount.compose_volumes(name))
        compose["services"]["ollama-embedding"]["volumes"] = [
            model_mount.compose_mount(name, "embedding", "/models")
        ]
        digest = embedding.configured_manifest(slot.config)
        if digest != embedding.MODEL_DIGEST:
            compose[embedding.CATALOG_MANIFEST] = digest
    return compose


def _build_slot(slot, state_fd, catalogs_fd, work_fd):
    """Run the creation steps; any failure quarantines the slot by phase."""
    phase = "stage_sources"
    try:
        _stage_tooling(slot, work_fd)
        phase = "build_hash_helper"
        hash_image, hash_image_id = _build_helper_image(slot, work_fd)
        phase = "bootstrap"
        _bootstrap_slot(slot, hash_image, hash_image_id)
        phase = "render_compose"
        compose = _render_compose(slot)
        phase = "validate_compose"
        _validate_slot_compose(slot, compose)
        _verify_slot_directories(slot, state_fd, catalogs_fd, work_fd)
        verify_dictionaries(slot.data_root, slot.identity["source_sha256"])
        storage.write_record(work_fd, "compose.json", compose)
        plan = {
            **slot.identity,
            "security_material_sha256": security_material_digest(
                slot.data_root
            ),
            "compose_sha256": _compose_digest(compose),
        }
        storage.write_record(work_fd, "plan.json", plan)
        return plan
    except Exception as error:
        storage.write_record(
            work_fd,
            "failure.json",
            {
                "schema_version": 1,
                "status": "quarantined",
                "error_type": type(error).__name__,
                "phase": phase,
                "active_modified": False,
            },
        )
        raise


def _create_slot(slot, state_fd, catalogs_fd):
    if len(os.listdir(catalogs_fd)) >= MAX_SLOTS:
        raise commands.BackendError(
            "catalog slot limit reached; archive retained slots first"
        )
    work_fd = storage.private_directory(
        catalogs_fd, slot.work_name, create=True
    )
    try:
        storage.write_record(work_fd, "started.json", slot.identity)
        return _build_slot(slot, state_fd, catalogs_fd, work_fd)
    finally:
        os.close(work_fd)


def _prepare_or_load(
    config,
    *,
    repo_root,
    bundle_path,
    manifest_sha256,
    revision,
    runner,
    allow_create,
    catalog_revision=None,
    service=None,
):
    """Share all sealed-source checks; readonly mode cannot create a slot."""
    if service is not None:
        return service_context(service)
    config, repo_root = _checked_request(config, repo_root, revision)
    bundle_path = storage.real_path(bundle_path)
    catalog = CatalogBundle.load(
        bundle_path, expected_manifest_sha256=manifest_sha256
    )
    runner = commands.default_runner(repo_root) if runner is None else runner
    sources = _sealed_sources(repo_root, revision, runner)
    revision = _slot_revision(
        config,
        catalog,
        bundle_path=bundle_path,
        manifest_sha256=manifest_sha256,
        repo_root=repo_root,
        revision=revision,
        runner=runner,
        catalog_revision=catalog_revision,
    )
    slot = _slot_layout(
        config,
        catalog,
        bundle_path=bundle_path,
        manifest_sha256=manifest_sha256,
        repo_root=repo_root,
        revision=revision,
        runner=runner,
        sources=sources,
    )
    state_fd = private_io.open_directory(config.state_root)
    catalogs_fd = None
    try:
        catalogs_fd = _open_catalogs(state_fd, allow_create)
        if slot.work_name in os.listdir(catalogs_fd):
            return _verify_existing_slot(slot, state_fd, catalogs_fd)
        if not allow_create:
            raise commands.BackendError(
                "catalog must be prepared before it can be loaded"
            )
        return _create_slot(slot, state_fd, catalogs_fd)
    finally:
        if catalogs_fd is not None:
            os.close(catalogs_fd)
        os.close(state_fd)


def service_context(service, *, generation=None):
    """Load the sealed bundle for a caller-verified Kubernetes runtime."""
    return dict(
        service=service,
        generation=generation,
        plan=service,
        bundle=CatalogBundle.load(
            storage.real_path(Path(service["bundle"])),
            expected_manifest_sha256=service["manifest_sha256"],
        ),
        compose=service["embedding"],
        root=Path(service["state"]),
    )


def prepare(
    config,
    *,
    repo_root,
    bundle_path=None,
    manifest_sha256=None,
    revision=None,
    runner=None,
    catalog_revision=None,
    existing_service=None,
):
    """Prepare an isolated Compose slot or verify a mounted Service runtime."""
    service = None
    if existing_service is not None:
        with existing_service.open("rb") as stream:
            service = metadata_source.strict_json(stream.read(16385))
        bundle_path = Path(service["bundle"])
        manifest_sha256 = service["manifest_sha256"]
        if not source_identity.verify_archive_revision(
            repo_root, service["revision"], service["source_archive_sha256"]
        ):
            raise policy.RuntimeError("catalog_shadow_source_mismatch")
    return _prepare_or_load(
        config,
        repo_root=repo_root,
        bundle_path=bundle_path,
        manifest_sha256=manifest_sha256,
        revision=revision,
        runner=runner,
        allow_create=True,
        catalog_revision=catalog_revision,
        service=service,
    )


def load_prepared(
    config,
    *,
    repo_root,
    bundle_path,
    manifest_sha256,
    revision,
    runner=None,
    catalog_revision=None,
):
    """Reverify plans without bootstrap, rendering, writes or creation."""
    return _prepare_or_load(
        config,
        repo_root=repo_root,
        bundle_path=bundle_path,
        manifest_sha256=manifest_sha256,
        revision=revision,
        runner=runner,
        allow_create=False,
        catalog_revision=catalog_revision,
    )


LEGACY_BUILD_FILES = (
    "deploy/docker/fess/Dockerfile",
    "deploy/docker/fess/Dockerfile.dockerignore",
    "deploy/docker/fess/entrypoint.sh",
    "deploy/docker/fess/fess_healthcheck.sh",
    "deploy/config/fess/scheduled_job.bulk",
)


def legacy_plan(plan):
    sources = plan.get("source_sha256", {})
    return type(sources) is dict and LEGACY_BUILD_FILES[0] in sources


def load_legacy(config, plan, bundle, *, repo_root, revision, runner):
    """Reverify a frozen Fess slot from its original committed recipe."""
    config, repo_root = _checked_request(config, repo_root, revision)
    origin = plan["revision"]
    if not REVISION.fullmatch(origin):
        raise commands.BackendError("invalid historical catalog revision")
    commands.command_output(
        runner,
        [
            "git",
            "-C",
            str(repo_root),
            "merge-base",
            "--is-ancestor",
            origin,
            revision,
        ],
    )
    names = set(STAGED_FILES) - {
        *DICTIONARY_FILES,
        DICTIONARY_ROOT + "SHA256SUMS",
    } | {
        "scripts/search_dictionary_permissions.py",
        *BUILD_FILES,
        *LEGACY_BUILD_FILES,
    }
    sources = {
        name: commands.command_output(
            runner, ["git", "-C", str(repo_root), "show", origin + ":" + name]
        ).encode("utf-8")
        for name in sorted(names)
    }
    slot = _slot_layout(
        config,
        bundle,
        bundle_path=storage.real_path(Path(plan["bundle_path"])),
        manifest_sha256=plan["manifest_sha256"],
        repo_root=repo_root,
        revision=origin,
        runner=runner,
        sources=sources,
    )
    state_fd = private_io.open_directory(config.state_root)
    try:
        catalogs_fd = _open_catalogs(state_fd, False)
        try:
            return _verify_existing_slot(
                slot, state_fd, catalogs_fd, legacy=True
            )
        finally:
            os.close(catalogs_fd)
    finally:
        os.close(state_fd)
