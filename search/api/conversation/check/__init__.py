"""Post-proposal checks for conversation planning."""

from enum import Enum


class ConditionOutcome(Enum):
    FILTER = "filter"
    RANK_ONLY = "rank_only"
    KEYWORD = "keyword"
    DROPPED_WITH_NOTICE = "dropped_with_notice"
    KEEP_PREVIOUS = "keep_previous"
