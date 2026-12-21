"""Reuse verified native document vectors through bounded private exports.

The caller owns the product and catalog operation locks. Cached native content
and vectors never carry metadata, permissions or deployment authority into a
new
catalog. A durable intent permits deterministic recovery before its first pass.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import stat
import uuid

from search.catalog import embedding
from search.catalog.bundle import CatalogBundle
from search.catalog.index_name import catalog_index
from search.operations.catalog import (
    backend,
    chunks,
    execution,
    projection,
    schema,
)
from search.operations.catalog.policy import RuntimeError
from search.operations.shared import private_io
from search.serialization import strict_json


MAX_ENTRY_BYTES = 2 * 1024**2
MAX_MANIFEST_BYTES = 8 * 1024**2
MAX_EXPORT_BYTES = 256 * 1024**2
MAX_RECORDS = 10_000
SLOT = re.compile(r"[0-9a-f]{12}-[0-9a-f]{12}\Z")
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
RUN_ID = re.compile(r"[0-9a-f]{32}\Z")
NATIVE_FIELDS = {"content", "content_chunk_vector", "content_chunk_status"}
LEGACY_MODEL = "granite-embedding:278m"
LEGACY_MANIFEST = (
    "1a37926bf842899cbf90583e3932f3820548716d9d07661ba622199ffe95c552"
)
LEGACY_REQUEST = {"truncate": True, "document_prefix": ""}
# Source digests that bind the old request path to the pinned plugin.
LEGACY_BUILD_ARGUMENTS = {
    "FESS_BASE_IMAGE": (
        "ghcr.io/codelibs/fess:15.8.0@"
        "sha256:442a58831e87aae6ae22ef60e0536ececbda553bd5f5e8e5dc98cc022578dc75"
    ),
    "FESS_OLLAMA_PLUGIN_URL": (
        "https://maven.codelibs.org/release/org/codelibs/fess/"
        "fess-llm-ollama/15.8.0/fess-llm-ollama-15.8.0.jar"
    ),
    "FESS_OLLAMA_PLUGIN_SHA256": (
        "08301d94101404ea8fd4ae9efb12cb61cf7d2f28b554653a1b65ee5233d39b84"
    ),
}
LEGACY_SOURCES = {
    "deploy/docker/fess/Dockerfile": (
        "d0e697b1016b73a3832f236e2ada125863902c01fb8bc039791cd60c2b89953d"
    ),
    "deploy/docker/fess/Dockerfile.dockerignore": (
        "8a83f10c12ec526b0e9e12ab842f6ce2b2d0961cb0a6d332754b7727ab536d66"
    ),
    "deploy/docker/fess/entrypoint.sh": (
        "45a1dd9c0987c50b1ccb6427bf2c96d6e04b6bbd454f8cd5b66488d6d62d98ea"
    ),
    "deploy/docker/fess/fess_healthcheck.sh": (
        "826e599fa948fa2ed71e1c6bf27712a13f0617ec26e0d5eb57a55c679ee1ecf3"
    ),
    "deploy/config/fess/scheduled_job.bulk": (
        "abb580576f1f24a767ec32079fdb1a4b84b9d26281f8f923c1d7be3ac6723653"
    ),
}
PROFILE_FILES = tuple(LEGACY_SOURCES)


def _require(condition):
    if not condition:
        raise RuntimeError("catalog_vector_reuse_evidence_invalid")


def _digest(value):
    return hashlib.sha256(private_io.canonical(value)).hexdigest()


def _content_sha256(value):
    _require(
        type(value) is str and len(value) <= chunks.MAX_CONTENT_CHARACTERS
    )
    return hashlib.sha256(value.encode("utf-8", "strict")).hexdigest()


def _read(path, *, mode=0o600, limit=MAX_MANIFEST_BYTES):
    path = Path(path)
    descriptor = private_io.open_directory(path.parent)
    try:
        raw = private_io.read_file(
            descriptor, path.name, mode=mode, max_bytes=limit
        )
        private_io.verify_directory(descriptor, path.parent)
    finally:
        os.close(descriptor)
    value = strict_json(raw)
    _require(private_io.canonical(value) == raw)
    return value, hashlib.sha256(raw).hexdigest()


def _write(path, value, *, immutable=False, limit=MAX_MANIFEST_BYTES):
    path = Path(path)
    descriptor = private_io.open_directory(path.parent)
    try:
        raw = private_io.canonical(value)
        try:
            previous = private_io.read_file(
                descriptor,
                path.name,
                mode=0o400 if immutable else 0o600,
                max_bytes=limit,
            )
        except FileNotFoundError:
            if immutable:
                temporary = ".immutable-" + uuid.uuid4().hex
                private_io.write_file(
                    descriptor, temporary, raw, max_bytes=limit
                )
                leaf = os.open(
                    temporary, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=descriptor
                )
                try:
                    os.fchmod(leaf, 0o400)
                    os.fsync(leaf)
                finally:
                    os.close(leaf)
                try:
                    os.link(
                        temporary,
                        path.name,
                        src_dir_fd=descriptor,
                        dst_dir_fd=descriptor,
                        follow_symlinks=False,
                    )
                finally:
                    os.unlink(temporary, dir_fd=descriptor)
                os.fsync(descriptor)
            else:
                private_io.write_file(
                    descriptor, path.name, raw, max_bytes=limit
                )
        else:
            _require(previous == raw)
        private_io.verify_directory(descriptor, path.parent)
    finally:
        os.close(descriptor)
    return hashlib.sha256(raw).hexdigest()


def _directory(path):
    os.close(private_io.open_directory(path, create=True))
    return path


def _discard_temporaries(root):
    descriptor = private_io.open_directory(root)
    try:
        names = os.listdir(descriptor)
        _require(len(names) <= MAX_RECORDS + 5)
        for name in names:
            if (
                re.fullmatch(r"\.(?:record|immutable)-[0-9a-f]{32}", name)
                is None
            ):
                continue
            info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
            _require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.geteuid()
                and info.st_nlink in {1, 2}
                and stat.S_IMODE(info.st_mode) in {0o400, 0o600}
                and 1 <= info.st_size <= MAX_MANIFEST_BYTES
            )
            os.unlink(name, dir_fd=descriptor)
        os.fsync(descriptor)
        private_io.verify_directory(descriptor, root)
    finally:
        os.close(descriptor)


def _direct_profile(compose):
    ollama = compose["services"]["ollama-embedding"]
    environment = ollama["environment"]
    legacy = environment.get("DEPOSITAR_EMBEDDING_MODEL") == LEGACY_MODEL
    return {
        "schema_version": 2,
        "model": LEGACY_MODEL if legacy else embedding.MODEL,
        "model_manifest_sha256": (
            LEGACY_MANIFEST if legacy else embedding.catalog_manifest(compose)
        ),
        "dimensions": embedding.DIMENSIONS,
        "native_chunk_profile": chunks.PROFILE,
        "boundary_recipe": "fess-15.8.0-temurin-21",
        "request": (
            LEGACY_REQUEST
            if legacy
            else {
                "truncate": True,
                "document_template": embedding.DOCUMENT_TEMPLATE,
                "query_prefix": embedding.QUERY_PREFIX,
            }
        ),
        "embedding_image": ollama["image"],
        "embedding_environment": {
            key: value
            for key, value in environment.items()
            if key != "OLLAMA_HOST"
        },
    }


def _compatible_profile(target, donor):
    if target == donor:
        return True
    if (
        target["schema_version"] != 2
        or donor["schema_version"] != 1
        or target["request"] != LEGACY_REQUEST
    ):
        return False
    if (
        donor["fess_sources"] != LEGACY_SOURCES
        or donor["fess_build_arguments"] != LEGACY_BUILD_ARGUMENTS
    ):
        return False
    if any(
        target[key] != donor[key]
        for key in (
            "model",
            "model_manifest_sha256",
            "dimensions",
            "native_chunk_profile",
            "embedding_image",
        )
    ):
        return False
    environment = donor["fess_environment"]
    options = environment["FESS_JAVA_OPTS"].split()
    prefix = "-Dfess.system.content_chunker.embedding.ollama."
    required = {
        prefix + "document.prefix=",
        prefix + "model=" + LEGACY_MODEL,
        prefix + "api.url=http://127.0.0.1:11434",
        prefix + "query.prefix=",
    }
    return (
        environment["FESS_PLUGINS"] == ""
        and {item for item in options if item.startswith(prefix)} == required
        and target["embedding_environment"]
        == {
            key: value
            for key, value in donor["embedding_environment"].items()
            if key != "OLLAMA_HOST"
        }
    )


def _profile(context):
    services = context["compose"]["services"]
    if "fess-search" not in services:
        return _direct_profile(context["compose"])
    fess, ollama = services["fess-search"], services["ollama-embedding"]
    return {
        "schema_version": 1,
        "model": LEGACY_MODEL,
        "model_manifest_sha256": LEGACY_MANIFEST,
        "dimensions": embedding.DIMENSIONS,
        "native_chunk_profile": chunks.PROFILE,
        "fess_build_arguments": fess["build"]["args"],
        "fess_environment": fess["environment"],
        "fess_sources": {
            name: hashlib.sha256(
                execution.sealed_source(context, name)
            ).hexdigest()
            for name in PROFILE_FILES
        },
        "embedding_image": ollama["image"],
        "embedding_environment": ollama["environment"],
    }


def _query_proof(root, source, ready, vector_digest):
    _require(
        type(ready) is dict
        and set(ready) == {"identity", "run_id", "complete_sha256"}
        and type(ready["run_id"]) is str
        and RUN_ID.fullmatch(ready["run_id"]) is not None
        and type(ready["identity"]) is dict
        and projection.same_json(
            {key: ready["identity"].get(key) for key in source}, source
        )
        and ready["identity"].get("vectors_sha256") == vector_digest
    )
    history = root / "query-operations"
    identity, _ = _read(history / "identity.json")
    _require(projection.same_json(identity, ready["identity"]))
    run = history / ready["run_id"]
    started, started_sha = _read(run / "started.json")
    complete, complete_sha = _read(run / "complete.json")
    _require(
        projection.same_json(
            started, {"identity": identity, "run_id": ready["run_id"]}
        )
        and complete_sha == ready["complete_sha256"]
        and complete.get("started_sha256") == started_sha
        and complete.get("reports", {})
        .get("projection", {})
        .get("vectors_sha256")
        == vector_digest
    )


def _record(original, native_content, vectors):
    native = chunks.validate(native_content, vectors, original)
    return {
        "schema_version": 1,
        "content_sha256": _content_sha256(original),
        **native,
    }


def _source_profile(root, plan, manifest):
    """Bind exported inputs to the original completed catalog recipe."""
    compose, compose_sha = _read(root / "compose.json")
    _require(compose_sha == plan["compose_sha256"])
    if "fess-search" not in compose["services"]:
        completion, _ = _read(root / "catalog-build.json")
        _require(
            completion["recipe_sha256"]
            == manifest["query_ready"]["identity"]["recipe_sha256"]
            and completion["vectors_sha256"] == manifest["vectors_sha256"]
            and completion["profile"]
            == manifest["profile"]
            == _direct_profile(compose)
        )
        return
    recipe, recipe_sha = _read(root / "vector-operations/recipe.json")
    _require(
        recipe_sha == manifest["query_ready"]["identity"].get("recipe_sha256")
        and compose_sha == plan["compose_sha256"]
    )
    fess = compose["services"]["fess-search"]
    ollama = compose["services"]["ollama-embedding"]
    options = fess["environment"]["FESS_JAVA_OPTS"].split()
    native = {}
    for key in chunks.PROFILE:
        prefix = "-Dfess.system.content_chunker." + key + "="
        values = [
            value[len(prefix) :]
            for value in options
            if value.startswith(prefix)
        ]
        _require(len(values) == 1)
        native[key] = values[0]
    sources = {name: plan["source_sha256"][name] for name in PROFILE_FILES}
    _require(
        all(
            type(value) is str and SHA256.fullmatch(value) is not None
            for value in sources.values()
        )
    )
    expected = {
        "schema_version": 1,
        "model": recipe["embedding_model"],
        "model_manifest_sha256": recipe["embedding_manifest_sha256"],
        "dimensions": recipe["dimensions"],
        "native_chunk_profile": native,
        "fess_build_arguments": fess["build"]["args"],
        "fess_environment": fess["environment"],
        "fess_sources": sources,
        "embedding_image": ollama["image"],
        "embedding_environment": ollama["environment"],
    }
    _require(
        type(manifest["profile"]) is dict
        and type(manifest["profile"].get("schema_version")) is int
        and projection.same_json(manifest["profile"], expected)
    )


def _load_record(exported, entry, original):
    digest = entry["record_sha256"]
    _require(type(digest) is str and SHA256.fullmatch(digest) is not None)
    value, actual = _read(
        exported / (digest + ".json"), mode=0o400, limit=MAX_ENTRY_BYTES
    )
    _require(
        actual == digest
        and type(value) is dict
        and set(value)
        == {
            "schema_version",
            "content_sha256",
            "content",
            "content_chunk_vector",
        }
        and type(value["schema_version"]) is int
        and value["schema_version"] == 1
        and value["content_sha256"]
        == entry["content_sha256"]
        == _content_sha256(original)
    )
    native = chunks.validate(
        value["content"], value["content_chunk_vector"], original
    )
    _require(chunks.digest(native) == entry["vectors_sha256"])
    return {**native, "content_chunk_status": "done"}


def _published_entries(manifest):
    entries = manifest["entries"]
    record_bytes = manifest["record_bytes"]
    if (
        type(entries) is not list
        or not 1 <= len(entries) <= MAX_RECORDS
        or type(record_bytes) is not int
        or not 0 <= record_bytes <= MAX_EXPORT_BYTES
    ):
        raise RuntimeError("catalog_vector_reuse_evidence_invalid")
    return entries, record_bytes


def _record_filename(digest: object) -> str:
    if type(digest) is not str or SHA256.fullmatch(digest) is None:
        raise RuntimeError("catalog_vector_reuse_evidence_invalid")
    return digest + ".json"


def _published(root, profile, *, exported=None, bundle=None):
    exported = exported or root / "vector-cache"
    try:
        manifest, manifest_sha = _read(exported / "manifest.json", mode=0o400)
    except FileNotFoundError:
        return None
    _require(
        type(manifest) is dict
        and set(manifest)
        == {
            "schema_version",
            "source",
            "profile",
            "profile_sha256",
            "query_ready",
            "vectors_sha256",
            "entries",
            "cached_count",
            "skipped_size_limit_count",
            "record_bytes",
        }
        and type(manifest["schema_version"]) is int
        and manifest["schema_version"] == 1
        and manifest["profile_sha256"] == _digest(manifest["profile"])
    )
    entries, record_bytes = _published_entries(manifest)
    plan, _ = _read(root / "plan.json")
    bundle = bundle or CatalogBundle.load(
        Path(plan["bundle_path"]),
        expected_manifest_sha256=plan["manifest_sha256"],
    )
    _require(
        bundle.manifest_sha256 == plan["manifest_sha256"]
        and root.name == bundle.bundle_id[:12] + "-" + plan["revision"][:12]
        and projection.same_json(
            manifest["source"],
            execution.catalog_identity({"plan": plan, "bundle": bundle}),
        )
        and plan["document_count"] == len(bundle.documents)
    )
    _query_proof(
        root,
        manifest["source"],
        manifest["query_ready"],
        manifest["vectors_sha256"],
    )
    _source_profile(root, plan, manifest)
    documents = {row["dataset_id"]: row for row in bundle.documents}
    identifiers = []
    files = {"manifest.json", "export-started.json"}
    hashes, cached = [], 0
    for entry in entries:
        _require(
            type(entry) is dict
            and set(entry)
            == {
                "dataset_id",
                "content_sha256",
                "vectors_sha256",
                "record_sha256",
            }
            and entry["dataset_id"] in documents
            and entry["content_sha256"]
            == _content_sha256(documents[entry["dataset_id"]]["content"])
            and type(entry["vectors_sha256"]) is str
            and SHA256.fullmatch(entry["vectors_sha256"]) is not None
        )
        identifiers.append(entry["dataset_id"])
        hashes.append((entry["dataset_id"], entry["vectors_sha256"]))
        digest = entry["record_sha256"]
        if digest is not None:
            files.add(_record_filename(digest))
            cached += 1
    _require(
        identifiers == sorted(documents)
        and len(set(identifiers)) == len(documents)
        and _digest(hashes) == manifest["vectors_sha256"]
        and type(manifest["cached_count"]) is int
        and manifest["cached_count"] == cached
        and type(manifest["skipped_size_limit_count"]) is int
        and manifest["skipped_size_limit_count"] == len(documents) - cached
        and set(os.listdir(exported)) == files
    )
    sizes = []
    for name in files - {"manifest.json", "export-started.json"}:
        info = (exported / name).lstat()
        _require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o400
            and 1 <= info.st_size <= MAX_ENTRY_BYTES
        )
        sizes.append(info.st_size)
    _require(sum(sizes) == record_bytes)
    intent, _ = _read(exported / "export-started.json")
    _require(
        projection.same_json(
            intent,
            {
                key: manifest[key]
                for key in (
                    "source",
                    "profile",
                    "profile_sha256",
                    "query_ready",
                    "vectors_sha256",
                )
            },
        )
    )
    if not _compatible_profile(profile, manifest["profile"]):
        return None
    return {
        "exported": exported,
        "manifest": manifest,
        "manifest_sha256": manifest_sha,
        "titles": {key: row["title"] for key, row in documents.items()},
    }


def _export(context, client, scan, query_ready_record):
    _require(1 <= len(context["bundle"].documents) <= MAX_RECORDS)
    profile = _profile(context)
    source = execution.catalog_identity(context)
    _query_proof(
        context["root"], source, query_ready_record, scan["vectors_sha256"]
    )
    exported = context["root"] / "vector-cache"
    if exported.exists():
        _discard_temporaries(exported)
    previous = _published(context["root"], profile)
    if previous is not None:
        _require(
            previous["manifest"]["vectors_sha256"] == scan["vectors_sha256"]
        )
        return {
            "status": "already-exported",
            "cached_documents": previous["manifest"]["cached_count"],
            "skipped_size_limit_documents": previous["manifest"][
                "skipped_size_limit_count"
            ],
        }
    exported = _directory(context["root"] / "vector-cache")
    intent = {
        "source": source,
        "profile": profile,
        "profile_sha256": _digest(profile),
        "query_ready": query_ready_record,
        "vectors_sha256": scan["vectors_sha256"],
    }
    try:
        saved, _ = _read(exported / "export-started.json")
    except FileNotFoundError:
        _write(exported / "export-started.json", intent)
    else:
        _require(
            set(saved) == set(intent)
            and all(
                projection.same_json(saved[key], intent[key])
                for key in intent
                if key != "query_ready"
            )
        )
        _query_proof(
            context["root"],
            source,
            saved["query_ready"],
            scan["vectors_sha256"],
        )
        intent = saved
    entries, stored, stored_bytes = [], {}, 0

    def capture(identifier, original, native_content, vectors):
        nonlocal stored_bytes
        value = _record(original, native_content, vectors)
        raw = private_io.canonical(value)
        native = {
            key: value[key] for key in ("content", "content_chunk_vector")
        }
        digest = None
        candidate = hashlib.sha256(raw).hexdigest()
        if len(raw) <= MAX_ENTRY_BYTES and (
            candidate in stored or stored_bytes + len(raw) <= MAX_EXPORT_BYTES
        ):
            digest = candidate
            _write(
                exported / (digest + ".json"),
                value,
                immutable=True,
                limit=MAX_ENTRY_BYTES,
            )
            if digest not in stored:
                stored_bytes += len(raw)
            stored[digest] = len(raw)
        entries.append(
            {
                "dataset_id": identifier,
                "content_sha256": value["content_sha256"],
                "vectors_sha256": chunks.digest(native),
                "record_sha256": digest,
            }
        )

    observed = projection.verify_vectors(
        client, context["bundle"], scan["index"], capture=capture
    )
    _require(projection.same_json(observed, scan))
    entries.sort(key=lambda row: row["dataset_id"])
    _require(len(entries) == len(context["bundle"].documents))
    cached = sum(row["record_sha256"] is not None for row in entries)
    manifest = {
        "schema_version": 1,
        **intent,
        "entries": entries,
        "cached_count": cached,
        "skipped_size_limit_count": len(entries) - cached,
        "record_bytes": stored_bytes,
    }
    _write(exported / "manifest.json", manifest, immutable=True)
    _require(_published(context["root"], profile) is not None)
    return {
        "status": "exported",
        "cached_documents": cached,
        "skipped_size_limit_documents": len(entries) - cached,
    }


def export(context, client, scan, query_ready_record):
    """Publish a complete verified catalog's immutable native-vector export."""
    try:
        return _export(context, client, scan, query_ready_record)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise RuntimeError("catalog_vector_reuse_export_invalid") from None


def _sources(context, profile):
    catalogs = context["root"].parent
    descriptor = private_io.open_directory(catalogs)
    try:
        names = os.listdir(descriptor)
        _require(len(names) <= backend.MAX_SLOTS)
        found = []
        for name in sorted(names):
            _require(SLOT.fullmatch(name) is not None)
            if name == context["root"].name:
                continue
            root = catalogs / name
            try:
                (root / "failure.json").lstat()
            except FileNotFoundError:
                pass
            else:
                continue
            exported = _published(root, profile)
            if exported is not None:
                found.append(exported)
        private_io.verify_directory(descriptor, catalogs)
        return found
    finally:
        os.close(descriptor)


def donor_lookup(context):
    """Return vectors from a compatible donor with identical model inputs."""
    profile = _profile(context)
    bundle = context["bundle"]
    if service := context.get("service"):
        donor = _published(
            Path(service["donor_root"]),
            profile,
            exported=Path(service["donor_cache"]),
            bundle=bundle,
        )
        if donor is None or (
            donor["manifest_sha256"] != service["donor_manifest_sha256"]
        ):
            raise RuntimeError("catalog_vector_reuse_evidence_invalid")
        donors = [donor]
    else:
        donors = _sources(context, profile)
    titled = "document_template" in profile.get("request", {})
    titles = (
        {row["dataset_id"]: row["title"] for row in bundle.documents}
        if titled
        else {}
    )
    by_input = {}
    for donor in donors:
        for entry in donor["manifest"]["entries"]:
            if entry["record_sha256"] is not None:
                title = donor["titles"][entry["dataset_id"]] if titled else ""
                key = (title or "none", entry["content_sha256"])
                by_input.setdefault(key, []).append((donor["exported"], entry))

    def load(identifier, content):
        original = "".join(content)
        key = (titles.get(identifier) or "none", _content_sha256(original))
        for exported, entry in by_input.get(key, ()):
            native = _load_record(exported, entry, original)
            if native["content"] == content:
                return native["content_chunk_vector"]
        return None

    return load


def routed_lookup(client, candidate, active, current_identity):
    """Reuse verified vectors from the last write-blocked routed generation."""
    bundle = CatalogBundle.load(
        Path(active["bundle_path"]),
        expected_manifest_sha256=active["manifest"],
    )
    if bundle.embedding_identity not in (None, current_identity):
        return lambda *_: None
    index = catalog_index(bundle.bundle_id, active.get("generation"))
    settings = projection._ok(client, "GET", "/" + index)[index]["settings"]
    _require(schema._settings(settings["index"]).get("blocks.write") == "true")
    targets = {row["dataset_id"]: row for row in candidate.documents}
    titles = {row["dataset_id"]: row["title"] for row in bundle.documents}
    cache, stored_bytes = {}, 0

    def capture(identifier, original, content, vectors):
        nonlocal stored_bytes
        target = targets.get(identifier)
        if (
            target
            and target["title"] == titles[identifier]
            and target["content"] == original
        ):
            raw = private_io.canonical(
                {"content": content, "content_chunk_vector": vectors}
            )
            if stored_bytes + len(raw) <= MAX_EXPORT_BYTES:
                cache[identifier] = raw
                stored_bytes += len(raw)

    proof = projection.verify_vectors(client, bundle, index, capture=capture)
    _require(proof["vectors_sha256"] == active["vectors_sha256"])

    def load(identifier, content):
        raw = cache.get(identifier)
        if raw is not None:
            value = strict_json(raw)
            if value["content"] == content:
                return value["content_chunk_vector"]
        return None

    return load
