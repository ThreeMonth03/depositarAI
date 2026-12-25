"""Limits shared by retrieval and its wire schemas."""

from depositarai.catalog.query import MAX_TOP_K

MAX_RETRIEVED = 2 * MAX_TOP_K
MAX_CARD_LANGUAGES = 32
MAX_PUBLIC_KEYS = 3
