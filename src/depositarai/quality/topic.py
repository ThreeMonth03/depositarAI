"""Match the subject against the concepts in an evaluation answer key."""

import re
from collections.abc import Sequence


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
