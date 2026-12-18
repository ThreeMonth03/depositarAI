"""Digest the deterministic catalog output exercised by the frozen sample."""

import gzip
import hashlib
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.ci.catalog_recipe_sample import sample
from search.catalog import embedding
from search.catalog.build.builder import build_bundle
from search.catalog.build.identity import RECIPE_VERSION
from search.catalog.bundle import ARTIFACT_NAMES, CatalogBundle
from search.catalog.index_name import catalog_index
from search.operations.catalog import access, chunks, schema, writer
from search.planning import conditions, predicates
from search.serialization import canonical_json

_IDENTITY = "0" * 64
_QUERY = {
    "time": {"start": "2020", "end": "2021"},
    "bbox": [121.4, 25.0, 121.6, 25.1],
    "formats": {"mode": "any", "include": ["CSV"], "exclude": ["PDF"]},
    "extensions": {"mode": "any", "include": ["csv"], "exclude": []},
    "language": {"mode": "any", "include": ["zho"], "exclude": []},
}


def _dataset_output(bundle, document, legacy_query):
    metadata = bundle.condition_metadata[document["dataset_id"]]
    projected = predicates.project(metadata)
    parts = chunks.split(document["content"])
    inputs = [
        embedding.document_text(document["title"], part) for part in parts
    ]
    fields = writer.source_fields(bundle, document, _IDENTITY)
    pending = [(fields, parts)]
    vector = [1.0] + [0.0] * (embedding.DIMENSIONS - 1)
    computed = writer._writes(
        pending, lambda *_: None, lambda texts: [vector] * len(texts)
    )
    carried = writer._writes(
        pending,
        lambda _, content: [{"vector": vector} for _ in content],
        lambda _: (),
    )
    return {
        "indexed": list(computed),
        "reused": list(carried),
        "embedding": embedding.request_payload(inputs, truncate=True),
        "conditions": conditions.classify_parts(projected, _QUERY),
        "legacy_conditions": predicates._classify_parts(
            projected,
            legacy_query,
            lambda name: predicates.format_state(projected, name),
        ),
    }


def _bundle_output(built):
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
    manifest["builder"].pop("recipe_version")
    manifest["artifacts"] = {
        name: {
            "expanded_sha256": hashlib.sha256(
                gzip.decompress((path / name).read_bytes())
            ).hexdigest(),
            "schema_version": manifest["artifacts"][name]["schema_version"],
        }
        for name in ARTIFACT_NAMES
    }
    legacy_query = predicates.validate_conditions(_QUERY)
    return {
        "manifest": manifest,
        "documents": [
            _dataset_output(bundle, row, legacy_query)
            for row in bundle.documents
        ],
        "mapping": schema.index_definition(),
        "role": access.role_definition(catalog_index(_IDENTITY)),
        "query_filters": conditions.compile_filters(_QUERY),
        "legacy_filters": predicates._compile_filters(
            legacy_query, predicates._format_terms
        ),
        "embedding_model": [embedding.MODEL_DIGEST, embedding.WEIGHTS_DIGEST],
    }


def sample_digest():
    rows, profiles = sample()
    with TemporaryDirectory(prefix="catalog-recipe-") as directory:
        root = Path(directory)
        source = root / "sample.jsonl"
        source.write_bytes(b"".join(canonical_json(row) for row in rows))
        output = root / "bundles"
        output.mkdir(mode=0o700)
        built = build_bundle(
            source,
            output,
            resource_context=profiles,
            recipe_version=RECIPE_VERSION,
        )
        return hashlib.sha256(
            canonical_json(_bundle_output(built))
        ).hexdigest()


if __name__ == "__main__":
    print(sample_digest())
