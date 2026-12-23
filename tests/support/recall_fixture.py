"""Fuse keyword and vector recall without an embedding service."""

from depositarai.api.retrieval import pipeline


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
