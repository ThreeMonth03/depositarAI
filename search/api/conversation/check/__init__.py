"""Post-proposal checks for conversation planning."""

from enum import Enum


class ConditionOutcome(Enum):
    """Describe a checked condition or an omitted edit."""

    FILTER = "filter"  # Apply a condition as a retrieval filter.
    RANK_ONLY = "rank_only"  # Use a condition for ranking.
    KEYWORD = "keyword"  # Keep condition wording for keyword matching.
    DROPPED_WITH_NOTICE = "dropped_with_notice"  # Omit an edit and explain it.
    KEEP_PREVIOUS = "keep_previous"  # Retain the same committed condition.
    NONE = "none"  # No condition or edit to apply.
    CLEARED = "cleared"  # Clear the condition.
