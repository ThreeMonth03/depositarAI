"""Check the cards of a list that was chosen directly or counted."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.conversation.execute import browse
from depositarai.api.conversation.execute.card_order import order_as_shown
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import CountSelection, SearchState
from depositarai.conditions.clock import normalize_context
from tests.support.dataset_fixtures import (
    condition_document,
    csv_context,
    evidence_document,
    formats,
    resource,
    result,
    upload,
)

from .test_catalog_properties import SETTINGS, _catalog, _ids, _page, _sealed


def test_browse_offers_more_only_for_another_visible_candidate():
    state = SearchState(browse=True, formats=formats(["CSV"]))
    match = (["CSV"], None, None, False)
    rows = [match] * 10 + [(["CSV"], None, None, True)]
    assert _page(_catalog(rows), state, 10).more_relevant is False
    assert _page(_catalog([*rows, match]), state, 10).more_relevant is True
    unknown = ([""], None, None, False)
    assert _page(_catalog([*rows, unknown]), state, 10).more_relevant is True


def test_a_newer_unknown_does_not_displace_a_confirmed_match():
    catalog = _catalog(
        [(["CSV"], None, None, False), ([""], None, None, False)]
    )
    first, newer = catalog[0].documents
    first["metadata_modified"] = "2025-01-01T00:00:00Z"
    newer["metadata_modified"] = "2026-01-01T00:00:00Z"
    state = SearchState(browse=True, formats=formats(["CSV"]))
    page = _page(catalog, state, 1)
    assert _ids(page) == [first["dataset_id"]]
    assert page.more_relevant


def test_a_failed_place_lookup_cannot_show_the_whole_catalog():
    catalog = _catalog([(["CSV"], None, None, False)])
    with (
        _sealed(catalog),
        patch.object(browse, "area_members", side_effect=ValueError),
    ):
        for source in ("map", None):
            state = SearchState(
                browse=True, place="county:67000", place_source=source
            )
            request = ConditionEditRequest(state=state, edit={"op": "repeat"})
            page = browse.browse_search(
                SETTINGS, request, state, "a" * 32, None
            )
            if source == "map":
                assert page is None
            else:
                assert page is not None and not page.cards


def test_more_of_a_list_keeps_its_cards_after_a_large_night():
    """More new matches than places must not push out what is on the page."""
    bundle, _ = catalog = _catalog([(["CSV"], None, None, False)] * 9)
    old, new = list(bundle.by_id)[:3], list(bundle.by_id)[3:]
    for number, key in enumerate((*old, *new), 1):
        bundle.by_id[key]["metadata_modified"] = f"2026-01-0{number}T00:00:00"
    state = SearchState(browse=True, formats=formats(["CSV"]))
    request = ConditionEditRequest(
        state=state,
        edit={"op": "repeat"},
        top_k=5,
        previous_dataset_ids=[old[1], old[2], old[0]],
    )
    count = CountSelection(
        scope=state, forms=[], reference=False, quoted=[], basis="CSV", lang=1
    )

    def pages():
        with _sealed(catalog):
            listed = browse.browse_search(
                SETTINGS, request, state, "test", None
            )
            counted, notice = browse.browse_count(
                SETTINGS, request, count, "test", None, browse.CountTopic()
            )
        assert counted.more_relevant
        for page in listed, counted:
            yield _ids(order_as_shown(page, request.shown_ids)), notice

    first = [old[1], old[2], old[0], new[5], new[4]]
    assert list(pages()) == [(first, "9 datasets match: CSV.")] * 2
    # A card that no longer matches leaves its place to the newest ones.
    pdf = condition_document(None, None, formats=["PDF"])
    bundle.condition_metadata[old[2]] = pdf
    first = [old[1], old[0], new[5], new[4], new[3]]
    assert list(pages()) == [(first, "8 datasets match: CSV.")] * 2


def test_a_change_of_a_list_does_not_keep_its_cards():
    catalog = _catalog([(["CSV"], None, None, False)] * 3)
    first, second, third = catalog[0].by_id
    value = {"group": "formats_include", "values": ["CSV"], "mode": "any"}
    request = ConditionEditRequest(
        state=SearchState(browse=True, place="county:67000"),
        top_k=2,
        previous_dataset_ids=[first],
        edit={"op": "add", "value": value},
    )
    with _sealed(catalog):
        state = SearchState(browse=True, formats=formats(["CSV"]))
        page = browse.browse_search(SETTINGS, request, state, "test", None)
    assert _ids(page) == [third, second]


def test_a_count_card_explains_its_file_and_town_matches():
    bundle, withdrawn = _catalog([(["CSV"], "2024", "2024", False)])
    key = next(iter(bundle.by_id))
    doc = bundle.by_id[key]
    name = "river_2024.csv"
    doc["url"] = result(1, 1.0)["url"]
    doc["resource_context"] = [csv_context(doc["url"], key, name, ["level"])]
    metadata = evidence_document(
        resource(upload(name), "PDF", "CSV"), start="2024", end="2024"
    )
    metadata["extent"] = {
        "provenance": "inferred_region",
        "codes": ["65000100"],
    }
    bundle.condition_metadata[key] = metadata
    display = {
        key: {"resources": [{"id": key, "name": name, "description": ""}]}
    }
    state = SearchState(
        browse=True,
        formats=formats(["CSV"]),
        time={"start": "2024", "end": "2024"},
        place="county:65000100",
    )
    request = ConditionEditRequest(state=state, edit={"op": "repeat"})
    count = CountSelection(
        scope=state, forms=[], reference=False, quoted=[], basis="CSV", lang=1
    )
    with _sealed((replace(bundle, display=display), withdrawn)):
        context = normalize_context(
            {"reference_time": "2024-05-01T00:00:00Z", "timezone": "UTC"}
        )
        page, _ = browse.browse_count(
            SETTINGS, request, count, "test", context, browse.CountTopic()
        )
    assert page.context_used.model_dump() == context
    card = page.cards[0]
    assert card.place_relation == "town"
    assert card.time_relation == "inside"
    assert card.format_match.name == name
    assert card.format_match.reason == "read"
    assert [file.name for file in card.matched_resources] == [name]


def test_browse_labels_only_confirmed_periods():
    catalog = _catalog(
        [
            (["CSV"], "2019", "2025", False),
            (["CSV"], "2022", "2023", False),
            (["CSV"], "2023", "2025", False),
            (["CSV"], None, "2023", False),
        ]
    )
    state = SearchState(browse=True, time={"start": "2021", "end": "2024"})
    page = _page(catalog, state)
    assert [card.time_relation for card in reversed(page.cards)] == [
        "covers",
        "inside",
        "partial",
        None,
    ]


def test_an_unknown_only_page_keeps_the_warning():
    catalog = _catalog([([""], None, None, False)])
    page = _page(catalog, SearchState(browse=True, formats=formats(["CSV"])))
    assert page.condition_counts.unknown == 1
    assert "unknown_condition_results_retained" in page.warnings


def test_a_second_withdrawal_during_card_rendering_blocks_the_page():
    catalog = _catalog([(["CSV"], None, None, False)] * 2)
    state = SearchState(browse=True)
    request = ConditionEditRequest(state=state, edit={"op": "repeat"})
    first, second = _ids(_page(catalog, state))
    assert first > second
    changes = [SimpleNamespace(ids=ids) for ids in (set(), {second})]
    with (
        _sealed(catalog),
        patch.object(browse, "withdrawals", side_effect=changes),
    ):
        assert (
            browse.browse_search(SETTINGS, request, state, "test", None)
            is None
        )
