"""Compare the outcome and the subject of a message with the answer key."""

import re
from collections.abc import Mapping, Sequence
from typing import Any

from depositarai.api.retrieval.card_fields import bounded_text
from depositarai.catalog.query import MAX_QUERY_CHARS


def normalized_form(text: str) -> str:
    return "".join(text.casefold().split())


def matches_concepts(topic: str, concepts: Sequence[Sequence[str]]) -> bool:
    """Consume one form per concept in any order, with nothing left."""
    return _covers(normalized_form(topic), concepts)


def _covers(words: str, concepts: Sequence[Sequence[str]]) -> bool:
    if not concepts:
        return not words.strip("\0")
    first, *others = concepts
    # A gap stays a gap, so that the words beside it can't form a new one.
    for form in first:
        literal = re.escape(normalized_form(form))
        # A lookahead also finds overlapping occurrences of the same form.
        for match in re.finditer(f"(?=({literal}))", words):
            start, end = match.span(1)
            if _covers(f"{words[:start]}\0{words[end:]}", others):
                return True
    return False


def _checked_topic(
    state: Mapping[str, Any], status: str | None, expected: Mapping[str, Any]
):
    topic = state.get("topic")
    browse = state.get("browse", False)
    if (
        topic is None
        or not bounded_text(topic, MAX_QUERY_CHARS)
        or type(browse) is not bool
        or (browse and topic)
        or (status == "ok" and not topic and not browse)
    ):
        return None, ["topic_missing"]
    if "topic_concepts" in expected and not matches_concepts(
        topic, expected["topic_concepts"]
    ):
        return topic, ["topic_mismatch"]
    return topic, []


def text_count(result: Mapping[str, Any]):
    """A count that answers without the list of its datasets."""
    return (
        result.get("reason") == "catalog_count"
        and result.get("search") is None
    )


# The count uses decimal digits, with a comma before each group of three.
_TOTAL = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)"


def has_count_answer(result: Mapping[str, Any]):
    """Check the opening total, before any conditions or other notices."""
    if text_count(result):
        text = result.get("message")
        if isinstance(text, str) and text.startswith(
            (
                "No dataset matches:",
                "No confirmed match:",
                "沒有資料集符合：",
                "沒有確認符合的資料集：",
            )
        ):
            return True
    else:
        notices = result.get("notices")
        text = result.get("followup_notice")
        if text is None and isinstance(notices, list) and notices:
            text = notices[0]
    return isinstance(text, str) and bool(
        re.match(
            rf"(?:The catalog has {_TOTAL} datasets\.|"
            rf"{_TOTAL} datasets? match(?:es)?:|"
            rf"目錄共有 {_TOTAL} 筆資料集。|有 {_TOTAL} 筆資料集符合：)",
            text,
        )
    )


def topic_issues(
    result: Mapping[str, Any],
    state: Mapping[str, Any],
    status: str | None,
    expected: Mapping[str, Any],
    previous_state: Mapping[str, Any] | None,
):
    """Check the declared outcome and continuity of the topic."""
    issues = []
    expected_status = expected.get("status", "ok")
    if status != expected_status:
        issues.append("status_mismatch")
    if result.get("reason") != expected.get("reason", "none"):
        issues.append("reason_mismatch")
    if text_count(result):
        status = None
    topic, problems = _checked_topic(state, status, expected)
    issues.extend(problems)
    previous = previous_state or {}
    previous_topic = previous.get("topic")
    if expected["retain_topic"] and (
        previous_topic is None or topic != previous_topic
    ):
        issues.append("topic_not_retained")
    if expected.get("topic_changed") and (
        previous_topic is None
        or topic == previous_topic
        or (not previous_topic and not previous.get("browse"))
    ):
        issues.append("topic_not_changed")
    return issues, topic
