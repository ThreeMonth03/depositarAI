"""Rewrite a reply for a website that still runs an older version.

Remove the rule for contract 42 after 2027-03-31, with its number in
transport/version.py: until then, a site can go back to it. The contract header
and reader_version stay, because the next change needs them.
"""

from collections.abc import Mapping
from typing import Any

from depositarai.transport.version import (
    PAGE_HELP_VERSION,
    SUPPORTED_CONTRACTS,
)

# The website sends its contract version so the API can omit newer fields.
TURN_CONTRACT_HEADER = "X-Depositar-Turn-Contract"
OVERVIEW_PUBLISHER_HEADER = "X-Depositar-Overview-Publishers"


def reader_version(headers: Mapping[str, str]):
    version = headers.get(TURN_CONTRACT_HEADER)
    if (
        version
        and version.isascii()
        and version.isdigit()
        and len(version) <= 3
    ):
        return int(version)
    return SUPPORTED_CONTRACTS[0]


def downgrade_turn(data: dict[str, Any], headers: Mapping[str, str]):
    version = reader_version(headers)
    search = data.get("search") or {}
    if headers.get(OVERVIEW_PUBLISHER_HEADER) != "1":
        for card in search.get("cards", ()):
            card.pop("organization_id", None)
    if version < PAGE_HELP_VERSION and data.get("about_site") == "help#page":
        del data["about_site"]
