"""Validate the feedback proofs on fresh BFF turn responses."""

import re
from inspect import getsource


def interaction_matches_result(value, result):
    """Require one answer proof and one proof per returned card."""
    search = result.get("search")
    if search is not None and type(search) is not dict:
        return False
    cards = [] if search is None else search.get("cards")

    def proof(item):
        return (
            type(item) is str
            and re.fullmatch(r"[0-9a-f]{32}", item) is not None
        )

    return (
        type(cards) is list
        and type(value) is dict
        and set(value) == {"answer", "cards"}
        and proof(value["answer"])
        and type(value["cards"]) is list
        and len(value["cards"]) == len(cards)
        and all(proof(item) for item in value["cards"])
    )


# Namespace probes run inside images without the host deployment modules.
INTERACTION_CHECK_SCRIPT = "\n" + getsource(interaction_matches_result)
