"""Limits shared by retrieval and its wire schemas."""

from depositarai.catalog.query import MAX_TOP_K

# Score up to 40 fused hits, keep up to 20, then return at most the
# requested top_k cards (five by default, ten on the first web page).
MAX_RETRIEVED = 2 * MAX_TOP_K
MAX_CARD_LANGUAGES = 32
MAX_MATCHING_COLUMNS = 3
MAX_MATCHED_RESOURCES = 3
MAX_PUBLIC_KEYS = 3
