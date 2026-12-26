# The catalog

This package builds, checks and reads the catalog file. It never downloads anything.
[The catalog](../../../docs/guide/reference/catalog.md) explains what is in it, and what you have to do
when you change how it is built.

The bundle keeps a file named `fess-documents.jsonl.gz`. Each line is a search document in the
field layout used by Fess, a search engine. The catalog builder writes these documents and the
index builder sends them directly to OpenSearch. The file name and the field names are part of
the bundle format.
