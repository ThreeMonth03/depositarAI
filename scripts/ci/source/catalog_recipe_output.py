"""Digest the deterministic catalog output exercised by the frozen sample."""

import gzip
import hashlib
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from depositarai.catalog import embedding
from depositarai.catalog.build.builder import build_bundle
from depositarai.catalog.build.identity import RECIPE_VERSION
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.index_name import catalog_index
from depositarai.catalog.layout import ARTIFACT_NAMES
from depositarai.operations.catalog import access, chunks, schema, writer
from depositarai.serialization import canonical_json
from scripts.ci.source.catalog_recipe_sample import sample

_IDENTITY = "0" * 64


def _dataset_output(bundle: CatalogBundle, document: Mapping[str, Any]):
    parts = chunks.split(document["content"])
    inputs = [
        embedding.document_text(document["title"], part) for part in parts
    ]
    fields = writer.source_fields(bundle, document, _IDENTITY)
    pending = [(fields, parts)]
    vector = [1.0] + [0.0] * (embedding.DIMENSIONS - 1)
    computed = writer.document_writes(
        pending, lambda *_: None, lambda texts: [vector] * len(texts)
    )
    carried = writer.document_writes(
        pending,
        lambda _, content: [{"vector": vector} for _ in content],
        lambda _: (),
    )
    request = embedding.request_payload(inputs, truncate=True)
    # This number depends on the machine, and the sample must not.
    request["options"]["num_thread"] = embedding.MAX_THREADS
    return {
        "indexed": list(computed),
        "reused": list(carried),
        "embedding": request,
    }


def _bundle_output(built: Mapping[str, Any]):
    path = Path(built["bundle_path"])
    bundle = CatalogBundle.load(
        path,
        expected_manifest_sha256=built["manifest_sha256"],
        expected_recipe_version=RECIPE_VERSION,
    )
    # Producer identity, compressed envelopes and their dependent catalog IDs
    # can vary independently of the expanded artifacts and index recipe.
    bundle = replace(bundle, bundle_id=_IDENTITY)
    manifest = dict(built["manifest"])
    manifest.pop("bundle_id")
    manifest["builder"] = dict(manifest["builder"])
    manifest["builder"].pop("source_sha256")
    manifest["artifacts"] = {
        name: {
            "expanded_sha256": hashlib.sha256(
                gzip.decompress((path / name).read_bytes())
            ).hexdigest(),
            "schema_version": manifest["artifacts"][name]["schema_version"],
        }
        for name in ARTIFACT_NAMES
    }
    return {
        "manifest": manifest,
        "documents": [
            _dataset_output(bundle, row) for row in bundle.documents
        ],
        "mapping": schema.index_definition(),
        "role": access.role_definition(catalog_index(_IDENTITY)),
        "embedding_model": [embedding.MODEL_DIGEST, embedding.WEIGHTS_DIGEST],
    }


def build_sample(root: Path):
    rows, profiles = sample(version=RECIPE_VERSION)
    source = root / "sample.jsonl"
    source.write_bytes(b"".join(canonical_json(row) for row in rows))
    output = root / "bundles"
    output.mkdir(mode=0o700)
    return build_bundle(
        source,
        output,
        resource_context=profiles,
        recipe_version=RECIPE_VERSION,
        embedding_identity=chunks.embedding_identity({}),
    )


def sample_digest():
    with TemporaryDirectory(prefix="catalog-recipe-") as directory:
        built = build_sample(Path(directory))
        return hashlib.sha256(
            canonical_json(_bundle_output(built))
        ).hexdigest()


if __name__ == "__main__":
    print(sample_digest())
