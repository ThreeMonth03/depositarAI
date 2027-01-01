"""Rewrite a reply for a website that still runs an older version.

Remove the rules for contracts 32 to 42 after 2027-03-31, with their numbers
in transport/version.py. The contract header and reader_version stay, because
the next change needs them. The app also asks reader_version, to leave out
work that an older website has no use for.
"""

from collections.abc import Mapping
from typing import Any

from depositarai.api.shared.catalog_limits import MAX_TOP_K
from depositarai.conditions.predicates import combine
from depositarai.transport.version import (
    ABOUT_SITE_VERSION,
    ALTERNATIVES_VERSION,
    CITATION_VERSION,
    COUNT_PAGE_VERSION,
    COUNT_SELECTION_VERSION,
    FORMAT_MATCH_VERSION,
    OLDEST_VERSION,
    OVERVIEW_FIELDS_VERSION,
    PAGE_HELP_VERSION,
    PLACE_CHOICES_VERSION,
    PLACE_RELATION_VERSION,
    REMOVAL_OFFERS_VERSION,
    RESULT_NOTE_VERSION,
    SEARCH_WORDS_VERSION,
    TURN_LOCALE_VERSION,
)

# The website sends its contract version so the API can omit newer fields.
TURN_CONTRACT_HEADER = "X-Depositar-Turn-Contract"
OVERVIEW_PUBLISHER_HEADER = "X-Depositar-Overview-Publishers"


def reader_version(headers: Mapping[str, str]):
    version = headers.get(TURN_CONTRACT_HEADER)
    if version is None and headers.get(OVERVIEW_PUBLISHER_HEADER) == "1":
        # The oldest website sends only the publisher header.
        return OLDEST_VERSION
    if (
        version
        and version.isascii()
        and version.isdigit()
        and len(version) <= 3
    ):
        return int(version)
    return CITATION_VERSION


def _without_publishers(search: dict[str, Any]):
    for card in search.get("cards", ()):
        card.pop("organization_id", None)


def _downgrade_offers(search: dict[str, Any], version: int):
    for card in search.get("cards", ()):
        if version < FORMAT_MATCH_VERSION:
            card.pop("format_match", None)
            presentation = card.get("presentation") or {}
            if presentation.pop("file_names", None) and not presentation:
                del card["presentation"]
        if version < PLACE_RELATION_VERSION:
            card.pop("place_relation", None)
    if version < ALTERNATIVES_VERSION:
        search.pop("alternatives", None)
    # Older readers only know the two short-list suggestions.
    if version < REMOVAL_OFFERS_VERSION:
        if not search.get("cards"):
            search.pop("filter_suggestions", None)
        elif "filter_suggestions" in search:
            search["filter_suggestions"] = [
                {"group": item["group"], "count": item["count"]}
                for item in search["filter_suggestions"]
                if item["count"] <= MAX_TOP_K
            ]


def _downgrade_selection(data: dict[str, Any], version: int):
    if version < COUNT_SELECTION_VERSION or (
        version < COUNT_PAGE_VERSION and data.get("search")
    ):
        data.pop("count_selection", None)
    elif version < COUNT_PAGE_VERSION:
        downgrade_count(data)


def downgrade_overview(data: dict[str, Any], headers: Mapping[str, str]):
    if reader_version(headers) < OVERVIEW_FIELDS_VERSION:
        data.pop("output_language", None)
        for sentence in data["sentences"]:
            sentence.pop("field", None)
            sentence.pop("resource_id", None)


# The fields of a turn that a website before this version refuses.
_NEWER_FIELDS = (
    ("about_site", ABOUT_SITE_VERSION),
    ("result_note", RESULT_NOTE_VERSION),
    ("search_words", SEARCH_WORDS_VERSION),
)


def _drop_newer_fields(data: dict[str, Any], version: int):
    for field, since in _NEWER_FIELDS:
        if version < since:
            data.pop(field, None)
    if version < PAGE_HELP_VERSION and data.get("about_site") == "help#page":
        del data["about_site"]


def downgrade_turn(data: dict[str, Any], headers: Mapping[str, str]):
    version = reader_version(headers)
    search = data.get("search") or {}
    if headers.get(OVERVIEW_PUBLISHER_HEADER) != "1":
        _without_publishers(search)
    _downgrade_selection(data, version)
    _downgrade_offers(search, version)
    _drop_newer_fields(data, version)
    if version >= TURN_LOCALE_VERSION:
        return
    if data["reason"] == "catalog_count":
        data["reason"] = (
            "catalog_metadata" if data["status"] == "ok" else "missing_topic"
        )
    if text := data.get("retrieval_text"):
        text.pop("search_words", None)
    search.pop("more_relevant", None)
    for card in search.get("cards", ()):
        card.pop("snippet_truncated", None)
    if version < PLACE_CHOICES_VERSION:
        _downgrade_search(search, version)
        _downgrade_places(data)
    if version <= OLDEST_VERSION:
        _downgrade_oldest_turn(data, search)


def _drop_state_field(data: dict[str, Any], field: str):
    """Remove a field from the current state and each recorded change."""
    for state in (data["state"], *data.get("changes", {}).values()):
        state.pop(field, None)


def _downgrade_places(data: dict[str, Any]):
    _drop_state_field(data, "place_choices")
    place = (data.get("plan") or {}).get("place") or {}
    place.pop("place_choices", None)
    details = data.get("notice_details", {})
    for notice in (
        details.get("message", {}),
        details.get("followup_notice", {}),
        *details.get("notices", ()),
    ):
        if notice.get("code") == "ambiguous_place":
            notice["params"].pop("codes", None)


def _downgrade_oldest_turn(data: dict[str, Any], search: dict[str, Any]):
    if "log_without_question" in data:
        data["private"] = data.pop("log_without_question")
    if data["reason"] == "earlier_search":
        data.update(reason="catalog_reference", plan=None)
    _drop_state_field(data, "file_access")
    if plan := data.get("plan"):
        plan.pop("file_access", None)
    if search:
        search["api_version"] = "1-draft"
        for field in ("parsed_conditions", "applied_conditions", "facets"):
            (search.get(field) or {}).pop("file_access", None)


def _downgrade_search(search: dict[str, Any], version: int):
    # Version 35 readers differ on citations and filter suggestions.
    # Omit both so either reader can validate the reply.
    search.pop("filter_suggestions", None)
    for card in search.get("cards", ()):
        card.pop("citation", None)
        presentation = card.get("presentation") or {}
        if files := presentation.pop("file_descriptions", None):
            presentation["summary"] = {
                "source": "resource_description",
                "text": files[0]["text"],
            }
        for resource in card["resource_context"]:
            resource.pop("csv_layout", None)
            resource.pop("one_row", None)
        if version <= OLDEST_VERSION:
            _downgrade_oldest_card(card, presentation)


def _downgrade_oldest_card(card: dict[str, Any], presentation: dict[str, Any]):
    for field in ("file_access", "time_relation", "coverage_source", "notes"):
        card.pop(field, None)
    presentation.pop("process_step", None)
    for resource in card["resource_context"]:
        resource.pop("matching_columns", None)
    parts = card["condition_parts"]
    if parts.pop("file_access", None):
        card["condition_status"] = (
            combine(parts.values()) if parts else "not_checked"
        )


def downgrade_count(data: dict[str, Any]):
    """Remove count-page details for a website or an API of contract 39."""
    if count := data.get("count_selection"):
        data["count_selection"] = {
            name: value
            for name, value in count.items()
            if name not in {"kind", "translation_failed", "added_fields"}
        }
