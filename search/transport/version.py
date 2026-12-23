"""Private API wire contract shared by runtime and operator admission."""

# 5: conditions-v1 format groups and per-condition card labels.
# 6: relevant_count orders results reaching the reranker relevance floor first.
# 7: /v1/overview returns cited, checked sentences about returned datasets.
# 8: turns return the plan they executed and the reranker scores of their
#    cards; the website keeps both for consented traces only.
# 9: literal file-extension condition groups in states, plans, conditions
#    and card labels.
# 10: plans carry the Chinese topic that ranks Chinese metadata when the
#     topic is written in another language.
# 11: a turn the waiting line cannot take returns status degraded: a plain
#     search of the latest text with no conditions, reranking or overview,
#     keeping the state.
# 12: a card's temporal_coverage has source metadata or title; a title's
#     period stands in when the metadata declares no dates.
# 13: a turn may apply one typed edit to committed conditions.
# 14: turns can suggest and atomically select one supported condition pair.
#     Typed edits reuse the retrieval and ranking text of the last search.
# 15: exact publisher, data type and language filters, facets, and TIFF.
# 16: cards can carry a separately inferred language.
# 17: cards can carry the publisher's language labels.
# 18: degraded text searches commit their literal query and clear conditions.
#     The BFF preserves a displayed choice's literal reply for fallback.
# 19: search state carries typed versus map area provenance.
# 20: localized file conflict and open coverage omission labels.
# 21: cards can carry a private publisher ID when the website asks for it.
# 22: a turn carries no pending question and offers no choices or condition
#     pairs. Its plan has only the edits that the API applied.
# 23: the reply can say which text ranked the datasets, and notices have only
#     the codes, labels and explanations that a turn sends.
# 24: an edit can carry the message that selected the previous results.
CONVERSATION_CONTRACT_VERSION = 24


def verify_ready(value, documents):
    if (
        type(value) is not dict
        or set(value) != {"ready", "documents", "reranker_ready"}
        or value["ready"] is not True
        or value["reranker_ready"] is not True
        or type(value["documents"]) is not int
        or value["documents"] != documents
    ):
        raise ValueError("readiness")
