"""Shared lexical/vector retrieval with the pinned upstream RRF component."""

from haystack import Document
from haystack.components.joiners import DocumentJoiner

BRANCHES = ("lexical", "vector")


def retrieve(client, queries, conditions, vectors, top_k):
    """Search both branches with each query text and fuse every ranking.

    Reciprocal rank fusion weighs each ranking equally, taken in a fixed
    order: each text's lexical, then vector hits. A failing branch fails
    the search rather than returning one-sided results.

    :param queries: the query, then the other forms it also retrieves with.
    :param vectors: the embedding of each query text, in the same order.
    :return: the fused documents, best first, and the IDs each branch found
        with any text.
    """
    rankings, found = [], {branch: [] for branch in BRANCHES}
    for query, vector in zip(queries, vectors, strict=True):
        for branch in BRANCHES:
            hits = client.retrieve(query, conditions, branch, vector)
            found[branch].extend(identifier for identifier, _ in hits)
            rankings.append(
                [
                    Document(id=identifier, score=score)
                    for identifier, score in hits
                ]
            )
    fusion = DocumentJoiner(join_mode="reciprocal_rank_fusion", top_k=top_k)
    return fusion.run(documents=rankings)["documents"], found
