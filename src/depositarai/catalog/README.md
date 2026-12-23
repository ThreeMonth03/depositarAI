# Sealed catalog contracts

The package builds and validates sealed metadata. The CLI entry point is
`PYTHONPATH=src python3 -m depositarai.catalog.build`. Query normalization, the physical index
name and the bounded embedding protocol are shared with retrieval.

The sealed bundle retains its existing artifact names and formats.
[Catalog operations](../operations/README.md) owns the OpenSearch schema,
chunking, native writer, vector reuse and runtime authority.
