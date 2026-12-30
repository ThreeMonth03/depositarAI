"""Fuse keyword and vector recall without an embedding service."""

from depositarai.api.retrieval import index, pipeline
from depositarai.catalog.embedding import DIMENSIONS


class BareIndex(index.IndexClient):
    """An index client that has neither a catalog nor a connection."""

    def __init__(self):
        pass


class RecordingIndex(BareIndex):
    """Record recall before index body construction, with scripted hits."""

    def __init__(self, rows, hits):
        self.by_id = {row["dataset_id"]: row for row in rows}
        self.calls = []
        self.hits = hits

    def embed(self, queries):
        self.calls.append(("embed", tuple(queries)))
        return [[float(i)] * DIMENSIONS for i in range(len(queries))]

    def retrieve(self, query, conditions, branch, vector):
        call = (branch, query, conditions)
        self.calls.append((*call, vector[0]) if vector is not None else call)
        return [(key, 1.0) for key in self.hits(query, branch)]


def retrieve(client, queries, conditions, vectors, top_k):
    """Recall with vectors that the test supplies, then fuse the results."""
    return pipeline._fuse_recall(
        client,
        queries,
        conditions,
        pipeline._lexical_recall(client, queries, conditions),
        pipeline._vector_recall(client, queries, conditions, vectors),
        top_k,
    )
