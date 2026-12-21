"""Shared slot metadata for catalog receipt and query tests."""


def host_context(root, bundle, manifest_sha256, document_count):
    return {
        "root": root,
        "data": root,
        "plan": {
            "schema_version": 1,
            "project": "depositar-ai-catalog-" + "a" * 12 + "-" + "b" * 12,
            "revision": "b" * 40,
            "manifest_sha256": manifest_sha256,
            "bundle_path": str(root / "bundle"),
            "document_count": document_count,
            "compose_sha256": "d" * 64,
            "security_material_sha256": "e" * 64,
        },
        "bundle": bundle,
        "compose": {
            "services": {"opensearch-search": {}, "ollama-embedding": {}}
        },
    }
