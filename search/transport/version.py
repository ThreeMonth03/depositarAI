"""Conversation wire version shared by runtime and operator admission."""

# 5: conditions-v1 format groups and per-condition card labels.
# 6: relevant_count orders results reaching the reranker relevance floor first.
# 7: /v1/overview returns cited, checked sentences about returned datasets.
# 8: turns return the plan they executed and the reranker scores of their
#    cards; the website keeps both for consented traces only.
# 9: literal file-extension condition groups in states, plans, conditions
#    and card labels.
CONVERSATION_CONTRACT_VERSION = 9
