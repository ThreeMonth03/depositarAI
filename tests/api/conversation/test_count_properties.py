"""Check that the counts agree with each other, on invented catalogs.

Nobody can say what the right number for a real catalog is. So each count is
compared with the slowest and simplest way to count the same records.
"""

import asyncio
import re
import time
import unicodedata
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from depositarai.api.conversation import catalog_counts, catalog_records
from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.execute import browse
from depositarai.api.conversation.message import Judged, MessageReading
from depositarai.api.conversation.turn.reply import Reply
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
    removable_conditions,
)
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval import index, retrieval_backend
from depositarai.api.retrieval.conditions import (
    executable_conditions,
    public_conditions,
)
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.api.retrieval.schemas import MAX_SUGGESTIONS
from depositarai.catalog.choices import CHOICES
from depositarai.catalog.query import MAX_TOP_K
from depositarai.conditions.query import validate_conditions
from tests.support.dataset_fixtures import (
    ConversationFixture,
    formats,
    in_memory,
)

from .test_catalog_properties import (
    ROWS,
    SETTINGS,
    YEARS,
    _catalog,
    _edit,
    _ids,
    _sealed,
)

# Single-year records give a disjoint division. Formats and licences can
# overlap, and a file with no format can hide another membership.
PUBLISHER = next(c for c in CHOICES if c.name == "publisher")
LABS = st.lists(
    st.sampled_from(("Bay Lab", "BAY LAB", "Ｂａｙ Lab", "Hill Lab")),
    max_size=3,
)
COUNT_ROWS = st.lists(
    st.tuples(
        st.lists(st.sampled_from(("", "csv", "CSV", "PDF")), max_size=3),
        YEARS,
        LABS,
        st.lists(st.sampled_from(("cc-by", "open", "pd")), max_size=3),
        st.sampled_from((None, "67000", "63000")),
        st.sampled_from(("River", "ＲＩＶＥＲ", "river 河流", "河流", "Rain")),
        st.booleans(),
    ),
    max_size=24,
)
FILTERS = {
    "time": {"start": "2024", "end": "2024"},
    "formats": formats(["CSV"]),
    "licence": formats(["cc-by"]),
    "publisher": formats(["Bay Lab"]),
    "place": "county:67000",
}
MIXED = [
    (
        ["CSV", "csv", "PDF"],
        "2024",
        ["Ｂａｙ Lab", "Bay Lab"],
        ["open", "cc-by"],
        "67000",
        "ＲＩＶＥＲ",
        False,
    ),
    (["csv", ""], None, ["BAY LAB"], [], None, "river 河流", False),
    ([""], "2025", [], ["pd"], "63000", "河流", False),
    (["CSV"], "2024", ["Bay Lab"], ["cc-by"], "67000", "River", True),
]


def _count_catalog(rows):
    bundle, withdrawn = _catalog(
        (files, year, year, hidden) for files, year, _, _, _, _, hidden in rows
    )
    for doc, row in zip(bundle.documents, rows, strict=True):
        _, _, labs, licences, county, title, _ = row
        doc.update(title=title, notes="")
        meta = bundle.condition_metadata[doc["dataset_id"]]
        meta.update(
            publisher=sorted(
                PUBLISHER.declared_labels({"organization": {"title": labs}})
            ),
            licence=sorted(set(licences)),
            inferred_county=county,
        )
    return replace(bundle), withdrawn


def _facts(row):
    files, year, labs, licences, county, title, hidden = row
    if hidden or unicodedata.normalize("NFKC", title).casefold() == "rain":
        return None
    return {
        "time": None if year is None else year == "2024",
        "formats": True
        if "CSV" in map(str.upper, files)
        else False
        if files and all(files)
        else None,
        "licence": "cc-by" in licences if licences else None,
        "publisher": any(
            unicodedata.normalize("NFKC", name) == "Bay Lab" for name in labs
        ),
        "place": county == "67000" if county else None,
    }


def _expected(bundle, rows, fields):
    matched, unknown = set(), set()
    for key, row in zip(bundle.by_id, rows, strict=True):
        facts = _facts(row)
        if facts is None:
            continue
        tests = [facts[name] for name in fields]
        if False not in tests:
            (unknown if None in tests else matched).add(key)
    return matched, unknown


def _numbers(text, lang):
    # The basis can contain a year. Count only numbers attached to datasets.
    if lang:
        matches = re.match(r"([\d,]+) datasets? match", text)
        missing = re.search(
            r"([\d,]+) (?:more|datasets?) can’t be checked", text
        )
    else:
        matches = re.match(r"有 ([\d,]+) 筆資料集符合", text)
        missing = re.search(r"另有 ([\d,]+) 筆的資訊不足", text)
    return tuple(
        int(m[1].replace(",", "")) if m else 0 for m in (matches, missing)
    )


def _count(state, topic, lang, kind="count", within=None):
    states = (within, state) if within else (state,)
    basis = catalog_counts._basis(states, topic, lang)
    text, total = browse.count_catalog(
        SETTINGS, state, topic, kind, lang, basis, within=within
    )
    assert _numbers(text, lang)[0] == total
    return text


@settings(max_examples=32)
@example(rows=MIXED, fields=list(FILTERS))
@given(rows=COUNT_ROWS, fields=st.permutations(tuple(FILTERS)))
def test_each_added_filter_counts_the_intersection_on_any_record_order(
    rows, fields
):
    catalog = _count_catalog(rows)
    bundle, withdrawn = catalog
    reverse = replace(bundle, documents=bundle.documents[::-1])
    topic = browse.CountTopic(("river", "河流"))
    state = SearchState(topic="river")
    previous, _ = _expected(bundle, rows, ())
    for i, field in enumerate(fields, 1):
        state = state.updated({field: FILTERS[field]})
        matched, unknown = _expected(bundle, rows, fields[:i])
        assert matched <= previous
        previous = matched
        with _sealed(catalog):
            text = _count(state, topic, 1)
            assert _numbers(text, 1) == (len(matched), len(unknown))
        with _sealed((reverse, withdrawn)):
            assert _count(state, topic, 1) == text
            split = _count(
                SearchState(topic="river").updated({field: FILTERS[field]}),
                topic,
                1,
                within=state.updated({field: None}),
            )
            assert _numbers(split, 1) == (len(matched), len(unknown))
            assert _numbers(_count(state, topic, 0), 0) == (
                len(matched),
                len(unknown),
            )


@settings(max_examples=24)
@example(rows=MIXED * 12, sizes=range(1, MAX_TOP_K + 1))
@given(rows=COUNT_ROWS, sizes=st.integers(1, MAX_TOP_K).map(lambda n: [n]))
def test_saved_count_opens_only_the_confirmed_rows(rows, sizes):
    catalog = _count_catalog(rows)
    bundle, withdrawn = catalog
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    engine.search.facets.bundle = bundle
    backend.translation = {"topic_zh": "河流"}
    backend.english = {"topic_en": ["river"]}
    with (
        _sealed(catalog),
        patch("asyncio.to_thread", in_memory),
        patch(
            "depositarai.api.conversation.execute.search.withdrawals",
            return_value=SimpleNamespace(ids=withdrawn),
        ),
        patch.object(
            catalog_records,
            "sealed_bundle",
            return_value=bundle,
        ),
        patch.object(
            catalog_records,
            "catalog_display_metadata",
            return_value={k: {"resources": []} for k in bundle.by_id},
        ),
    ):
        for lang, (query_text, topic) in enumerate(
            (
                ("河流有幾筆 CSV 資料集？", "河流"),
                ("How many river datasets have CSV?", "river"),
            )
        ):
            backend.plan = {
                "kind": "count",
                "topic": topic,
                "roles": {"1": "include"},
            }
            reply = asyncio.run(
                engine.turn(TurnRequest(query=query_text), "test")
            )
            assert reply.reason == "catalog_count"
            matched, unknown = _expected(bundle, rows, ["formats"])
            assert _numbers(reply.followup_notice or reply.message, lang) == (
                len(matched),
                len(unknown),
            )
            if not matched:
                assert reply.count_selection is None
                continue
            assert reply.state == reply.count_selection.scope
            assert reply.search.filter_scope == "catalog_selection"
            assert set(_ids(reply.search)) <= matched
            assert reply.search.more_relevant == (
                len(matched) > len(reply.search.cards)
            )
            for size in sizes:
                _open_pages(engine, reply, matched, size)


def _open_pages(engine, reply, matched, size):
    selection = reply.count_selection
    assert selection is not None
    shown = []
    for limit in range(size, MAX_TOP_K + size, size):
        limit = min(limit, MAX_TOP_K)
        edit = (
            {"op": "repeat"}
            if shown
            else {"op": "restore", "state": selection.scope}
        )
        request = ConditionEditRequest(
            state=selection.scope if shown else reply.state,
            edit=edit,
            count_selection=selection,
            top_k=limit,
            previous_dataset_ids=shown,
        )
        page = asyncio.run(engine.turn(request, "page"))
        assert page.followup_notice == reply.followup_notice
        assert page.search is not None
        ids = _ids(page.search)
        assert ids[: len(shown)] == shown
        assert len(ids) == len(set(ids)) == min(limit, len(matched))
        assert set(ids) <= matched
        assert page.search.more_relevant == (len(matched) > limit)
        if not page.search.more_relevant:
            assert set(ids) == matched
            break
        shown = ids


def test_count_names_the_intersection_and_only_names_each_part_once():
    state = SearchState(
        topic="river",
        time={"start": "2024", "end": "2024"},
        extensions={"include": ["csv"]},
        formats={"include": ["CSV"], "exclude": ["PDF"]},
        licence={"include": ["cc-by"]},
        place="county:67000",
    )
    topic = browse.CountTopic(("河流", "river water levels"))
    with _sealed(_count_catalog(MIXED)):
        text = _count(state, topic, 1, within=state)
        for part in (
            "title and description together",
            "“river”, “water”, and “levels”",
            "period 2024",
            "file suffix csv",
            "format not PDF",
            "CC BY",
            "Tainan",
        ):
            assert text.count(part) == 1, text
        assert "2024–2024" not in text
        assert "2024" in _count(state, topic, 0)


def test_a_text_only_count_respects_the_search_in_force():
    catalog = _count_catalog(MIXED)
    state = SearchState(topic="river", place="county:67000")
    with _sealed(catalog):
        for saved, expected in (
            (state, (1, 1)),
            (
                state.updated({"time": {"start": "2025", "end": "2025"}}),
                (0, 1),
            ),
        ):
            text = _count(SearchState(), browse.CountTopic(), 1, within=saved)
            assert _numbers(text, 1) == expected


def test_a_bare_total_and_a_page_share_the_same_withdrawal_set():
    bundle, withdrawn = _count_catalog(MIXED)
    with _sealed((bundle, withdrawn)):
        for limit in (0, 1):
            scan = browse.scan_count(
                SETTINGS,
                SearchState(),
                browse.CountTopic(),
                browse.CountSummary("count", 1, ""),
                limit=limit,
            )
            assert scan.answer == "The catalog has 3 datasets."
            assert scan.confirmed == 3
            assert scan.excluded == withdrawn
            assert len(scan.identifiers) == limit
            assert withdrawn.isdisjoint(scan.identifiers)


def test_a_subject_without_filters_cannot_use_the_unfiltered_total():
    catalog = _count_catalog(MIXED)
    with _sealed(catalog):
        topic = browse.CountTopic(("Rain",))
        text = _count(SearchState(topic="Rain"), topic, 1)
        assert text.startswith("No dataset matches:")
        topic = browse.CountTopic(("River",))
        text = _count(SearchState(topic="River"), topic, 1)
        assert text.startswith("2 datasets match:")


@pytest.mark.parametrize(
    "question",
    [
        "How many river datasets in CSV since 2024?",
        "How many river datasets since 2024 in CSV?",
    ],
)
def test_the_filters_of_a_count_have_one_order_in_any_wording(question: str):
    catalog = _count_catalog(MIXED)
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    engine.search.facets.bundle = catalog[0]
    backend.plan = {
        "kind": "count",
        "topic": "river",
        "roles": {"1": "include", "2": "include"},
    }
    with _sealed(catalog), patch("asyncio.to_thread", in_memory):
        reply = asyncio.run(engine.turn(TurnRequest(query=question), "test"))
    assert reply.count_selection is not None, reply.message
    assert reply.count_selection.added_fields == ["time", "formats"]


def test_count_does_not_restore_an_old_filter_after_a_second_addition():
    catalog = _count_catalog(MIXED)
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    engine.search.facets.bundle = catalog[0]
    state = SearchState(topic="river")
    with _sealed(catalog), patch("asyncio.to_thread", in_memory):
        selection = None
        for question, role, fields in (
            ("How many have CSV?", "include", ["formats"]),
            ("How many are from 2024?", "include", ["formats", "time"]),
            ("How many have PDF only?", "only", ["formats", "time"]),
        ):
            backend.plan = {"kind": "count", "roles": {"1": role}}
            request = TurnRequest(
                query=question, state=state, previous_count=selection
            )
            reply = asyncio.run(engine.turn(request, "test"))
            selection = reply.count_selection
            assert selection is not None, reply.message
            assert selection.added_fields == fields
            state = reply.state
        assert (
            state.formats == SearchState(formats={"include": ["PDF"]}).formats
        )
        assert state.time and state.time.start == "2024"
        assert reply.followup_notice.startswith("1 dataset matches:")


def test_a_count_with_a_saved_year_only_lists_datasets_of_that_year():
    catalog = _count_catalog(MIXED)
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    engine.search.facets.bundle = catalog[0]
    backend.plan = {"kind": "count", "roles": {"1": "include"}}
    state = SearchState(topic="river", time={"start": "2024", "end": "2024"})
    with _sealed(catalog), patch("asyncio.to_thread", in_memory):
        request = TurnRequest(query="How many have CSV?", state=state)
        page = asyncio.run(engine.turn(request, "test"))
        assert _ids(page.search) == [next(iter(catalog[0].by_id))]
        assert page.search.condition_counts.match == 1
        assert _numbers(page.followup_notice, 1) == (1, 1)
        assert page.state.time == state.time
        assert "2024" in page.followup_notice


def test_a_count_can_save_a_place_as_a_limit_but_not_a_preference():
    catalog = _count_catalog(MIXED)
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    engine.search.facets.bundle = catalog[0]
    backend.plan = {"kind": "count", "roles": {"1": "include"}}
    question = TurnRequest(
        query="How many of these are in Tainan?",
        state=SearchState(topic="river"),
    )
    with (
        _sealed(catalog),
        patch("asyncio.to_thread", in_memory),
        patch.object(FacetLabels, "supports_place", True),
    ):
        page = asyncio.run(engine.turn(question, "test"))
    assert page.state.place == "county:67000"
    assert page.count_selection.scope == page.state
    assert "Tainan" in page.followup_notice
    assert page.search.applied_conditions.place == page.state.place


def test_the_saved_forms_exclude_a_copied_question_frame():
    catalog = _count_catalog(MIXED)
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    engine.search.facets.bundle = catalog[0]
    backend.plan = {"kind": "count", "topic": "about river"}
    backend.translation = {"topic_zh": "河流"}
    request = TurnRequest(query="How many datasets about river?")
    with _sealed(catalog), patch("asyncio.to_thread", in_memory):
        reply = asyncio.run(engine.turn(request, "test"))
    assert reply.count_selection.forms == ["river", "河流"]
    assert reply.followup_notice.startswith("3 datasets match:")


def test_a_repeated_quotation_keeps_the_same_failed_translation():
    catalog = _count_catalog(MIXED)
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    engine.search.facets.bundle = catalog[0]
    backend.plan = {"kind": "count", "topic": "river"}
    backend.fail = "conversation_translate"
    query = 'How many "river" datasets?'
    with _sealed(catalog), patch("asyncio.to_thread", in_memory):
        first = asyncio.run(engine.turn(TurnRequest(query=query), "test"))
        assert first.count_selection.quoted == ["river"]
        assert first.count_selection.translation_failed
        backend.fail = None
        backend.translation = {"topic_zh": "河流"}
        backend.calls.clear()
        request = TurnRequest(
            query=query,
            state=first.state,
            previous_count=first.count_selection,
        )
        reply = asyncio.run(engine.turn(request, "test"))
        assert reply.followup_notice == first.followup_notice
        assert _ids(reply.search) == _ids(first.search)
        assert "conversation_translate" not in [op for op, *_ in backend.calls]


def test_a_count_keeps_the_exclusion_notice_and_its_text_fallback():
    catalog = _count_catalog(MIXED)
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    engine.search.facets.bundle = catalog[0]
    backend.plan = {"kind": "count", "topic": "river"}
    backend.fail = "conversation_translate"
    question = TurnRequest(query="How many river datasets except gulls?")
    with _sealed(catalog), patch("asyncio.to_thread", in_memory):
        page = asyncio.run(engine.turn(question, "test"))
        with patch.object(browse, "_selected_search", return_value=None):
            text = asyncio.run(engine.turn(question, "test"))
    assert page.search is not None
    assert text.search is None
    assert text.message == page.followup_notice
    assert "only they were counted" in text.message
    assert page.notices == text.notices
    assert "gulls" in page.notices[0]


def test_a_literal_site_without_a_listing_step_only_answers_the_count():
    catalog = _count_catalog(MIXED)
    settings = replace(SETTINGS, literal_search=True, rerank_enabled=False)
    backend = ConversationFixture()
    engine = ConversationEngine(settings, backend)
    request = TurnRequest(query="How many river datasets?")
    now = time.monotonic()
    turn = TurnContext(
        settings,
        backend,
        engine.search,
        request,
        "test",
        arrived=now,
        started=now,
    )
    decision = catalog_counts.PlannerDecision(
        Judged(MessageReading(request.state, (), False), ("count",)),
        Reply("count", topic="river"),
    )
    counter = catalog_counts.CountCatalog()
    counter.connected = frozenset({"answered"})
    with _sealed(catalog), patch("asyncio.to_thread", in_memory):
        port, reply = asyncio.run(counter.run(turn, decision))
        # A malformed catalog is distinct from a failed eligibility check.
        with (
            patch.object(
                browse, "sealed_bundle", side_effect=ValueError("bad catalog")
            ),
            pytest.raises(ValueError, match="bad catalog"),
        ):
            asyncio.run(counter.run(turn, decision))
    assert port == "answered"
    assert reply.search is None
    assert reply.message.startswith("2 datasets match:")
    assert not backend.calls


def test_the_wording_of_an_intersection_keeps_the_first_format():
    catalog = _count_catalog(MIXED)
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    engine.search.facets.bundle = catalog[0]
    backend.plan = {"kind": "count", "roles": {"1": "include"}}
    with _sealed(catalog), patch("asyncio.to_thread", in_memory):
        request = TurnRequest(
            query="How many have CSV?", state=SearchState(topic="river")
        )
        first = asyncio.run(engine.turn(request, "test"))
        for query, roles in (
            ("How many have PDF too?", {"1": "only"}),
            ("How many have both CSV and PDF?", {"1": "only", "2": "only"}),
        ):
            backend.plan = {"kind": "count", "roles": roles}
            request = TurnRequest(
                query=query,
                state=first.state,
                previous_count=first.count_selection,
            )
            # An intersection that cannot be saved has no page to sort.
            choose = patch.object(browse, "_page_ids", wraps=browse._page_ids)
            with choose as page_ids:
                reply = asyncio.run(engine.turn(request, "test"))
            page_ids.assert_not_called()
            assert reply.search is None
            assert reply.state == first.state
            assert "CSV" in reply.message and "PDF" in reply.message
            assert _numbers(reply.message, 1) == (1, 1)


def test_a_changed_catalog_keeps_the_translation_warning_on_the_fallback():
    catalog = _count_catalog(MIXED)
    bundle, withdrawn = catalog
    later = replace(
        bundle, documents=bundle.documents[2:], manifest_sha256="c" * 64
    )
    backend = ConversationFixture()
    engine = ConversationEngine(SETTINGS, backend)
    backend.plan = {"kind": "count", "topic": "river"}
    backend.fail = "conversation_translate"
    request = TurnRequest(query="How many river datasets?")
    with (
        _sealed((bundle, withdrawn)),
        patch("asyncio.to_thread", in_memory),
        patch.object(browse, "sealed_bundle", side_effect=[bundle, later]),
    ):
        reply = asyncio.run(engine.turn(request, "test"))
    assert reply.search is None
    assert reply.count_selection is None
    assert reply.message.startswith("No dataset matches:")
    assert "only they were counted" in reply.message


@settings(max_examples=24)
@example(
    rows=[
        (["CSV", "pdf", "CSV"], "2024", "2025", False),
        (["", "CSV"], None, "2024", False),
        (["PDF"], "2023", "2025", True),
    ]
)
@given(rows=ROWS)
def test_format_union_counts_each_dataset_once_even_with_unknown_files(rows):
    catalog = _catalog(rows)
    visible = [
        {value.upper() for value in files}
        for files, _, _, hidden in rows
        if not hidden
    ]
    with _sealed(catalog):
        for mode in ("any", "all"):
            for names in (["CSV"], ["PDF"], ["CSV", "PDF"], ["PDF", "CSV"]):
                selected = set(names)
                checks = [
                    bool(selected & values)
                    if mode == "any"
                    else selected <= values
                    for values in visible
                ]
                unknown = sum(
                    not found and (not values or "" in values)
                    for found, values in zip(checks, visible, strict=True)
                )
                state = SearchState.model_validate(
                    {"formats": formats(names, mode)}
                )
                text = _count(state, browse.CountTopic(), 1)
                assert _numbers(text, 1) == (sum(checks), unknown)


def _covered_years(rows):
    """Return the years of all whole periods, and how many lack an end."""
    spans = [row[1:3] for row in rows if not row[3]]
    whole = [sorted(map(int, span)) for span in spans if all(span)]
    years = {year for low, high in whole for year in range(low, high + 1)}
    return years, len(spans) - len(whole)


@settings(max_examples=32)
@example(
    rows=[
        ([], "2023", "2025", False),
        ([], "2024", "2024", False),
        ([], "2024", None, False),
        ([], None, None, False),
    ]
)
@given(rows=ROWS)
def test_year_ranges_are_the_union_of_complete_coverage(rows):
    catalog = _catalog(rows)
    years, incomplete = _covered_years(rows)
    with _sealed(catalog):
        for lang in (0, 1):
            text, total = browse.count_catalog(
                SETTINGS,
                SearchState(),
                browse.CountTopic(),
                "years",
                lang,
                "",
            )
            assert total == sum(not row[-1] for row in rows)
            reported = set()
            for lo, hi in re.findall(r"(\d{4})(?:–(\d{4}))?", text):
                reported.update(range(int(lo), int(hi or lo) + 1))
            assert reported == years
            if years:
                assert ("According to" if lang else "依目錄記載") in text
            if years and incomplete:
                assert f" {incomplete} " in text


@settings(max_examples=32)
@example(rows=MIXED)
@given(rows=COUNT_ROWS)
def test_leaders_count_each_publisher_once_per_confirmed_dataset(rows):
    catalog = _count_catalog(rows)
    bundle, withdrawn = catalog
    topic = browse.CountTopic(("river", "河流"))
    state = SearchState.model_validate({"formats": formats(["CSV"])})
    matched, unknown = _expected(bundle, rows, ["formats"])
    publishers = [
        {unicodedata.normalize("NFKC", label) for label in row[2]}
        for key, row in zip(bundle.by_id, rows, strict=True)
        if key in matched
    ]
    totals = Counter(label for labels in publishers for label in labels)
    missing = sum(not labels for labels in publishers)
    with _sealed(catalog):
        text = _count(state, topic, 1, "top_publisher")
        assert _numbers(text, 1) == (len(matched), len(unknown))
        if not totals:
            assert "largest number" not in text
            return
        most = max(totals.values())
        for label, count in totals.items():
            assert (label in text) == (count == most)
        assert f"({most}" in text
        if missing:
            assert f" {missing} " in text
    reverse = replace(bundle, documents=bundle.documents[::-1])
    with _sealed((reverse, withdrawn)):
        assert _count(state, topic, 1, "top_publisher") == text


@settings(max_examples=24)
@example(rows=MIXED * 400, positions=[0, 0, 1, 3, 1600])
@given(
    rows=COUNT_ROWS,
    positions=st.lists(st.integers(0, 24), min_size=1, max_size=30),
)
def test_fast_totals_and_exclusions_agree_with_a_scan(rows, positions):
    catalog = _count_catalog(rows)
    bundle, withdrawn = catalog
    withdrawn.add("absent")
    eligible = {
        doc["dataset_id"]
        for doc in bundle.documents
        if doc["dataset_id"] not in withdrawn
    }
    ids = list(bundle.by_id)
    refs = [ids[pos] if pos < len(ids) else "absent" for pos in positions]
    with _sealed(catalog):
        for topic, expected in (
            (browse.CountTopic(), eligible),
            (browse.CountTopic(reference_ids=refs), eligible & set(refs)),
        ):
            text, total = browse.count_catalog(
                SETTINGS, SearchState(), topic, "count", 1, ""
            )
            assert total == len(expected)
            assert f"{total:,} datasets" in text
    conditions = {name: FILTERS[name] for name in ("publisher", "licence")}
    excluded = index.outside_choices(bundle, validate_conditions(conditions))
    for key, row in bundle.condition_metadata.items():
        parts = index.condition_parts(key, row, conditions, None)
        assert (key in excluded) == ("outside" in parts.values())


def _matching_keys(bundle, keys, state):
    conditions = executable_conditions(public_conditions(state.model_dump()))
    area = (
        index.code_area_members(bundle.condition_metadata, state.place)
        if state.place
        else None
    )
    return {
        key
        for key in keys
        if all(
            part == "match"
            for part in index.condition_parts(
                key, bundle.condition_metadata[key], conditions, area
            ).values()
        )
    }


@settings(max_examples=32)
@example(
    rows=[
        (["CSV"], "2024", ["Bay Lab"], ["cc-by"], "67000", "River", False),
        (["PDF"], "2024", ["Bay Lab"], ["cc-by"], "67000", "河流", False),
        ([""], "2024", ["Bay Lab"], ["cc-by"], "67000", "river 河流", False),
    ],
    fields=["formats", "publisher", "time"],
    size=1,
)
@given(
    rows=COUNT_ROWS,
    fields=st.lists(st.sampled_from(tuple(FILTERS)), unique=True, min_size=1),
    size=st.integers(0, 3),
)
def test_removal_counts_agree_with_rescanning_after_each_edit(
    rows, fields, size
):
    bundle, withdrawn = _count_catalog(rows)
    state = SearchState.model_validate(
        {"topic": "river", **{field: FILTERS[field] for field in fields}}
    )
    topic = {
        key
        for key, row in zip(bundle.by_id, rows, strict=True)
        if _facts(row) is not None
    }
    matched, unknown = _expected(bundle, rows, fields)
    shown = sorted(matched | unknown)[:size]
    payload = {
        "topic": "river",
        "translation": "河流",
        "conditions": executable_conditions(
            public_conditions(state.model_dump())
        ),
        "shown": shown,
        "withdrawn": sorted(withdrawn),
    }
    with (
        patch.object(retrieval_backend, "sealed_bundle", return_value=bundle),
        patch.object(
            index,
            "area_members",
            side_effect=lambda _, place: index.code_area_members(
                bundle.condition_metadata, place
            ),
        ),
        patch.object(retrieval_backend, "_rank_examples", return_value={}),
    ):
        offers = retrieval_backend._filter_suggestions(payload, SETTINGS)
    # A short page offers only new, proven gains. A row that was already
    # eligible with a doubt isn't a new gain, even if it was off the page.
    gains = {}
    for group in removable_conditions(state):
        edited = _edit(state, {"op": "remove", "group": group})
        after = _matching_keys(bundle, topic, edited)
        added = after - matched - (unknown if shown else set())
        if added:
            gains[group] = len(added) if shown else len(after)
    if not gains and topic and not shown:
        gains["all"] = len(topic)
    limit = 2 if shown else MAX_SUGGESTIONS
    expected = sorted(gains.values(), reverse=True)[:limit]
    assert [offer["count"] for offer in offers["suggestions"]] == expected
    for offer in offers["suggestions"]:
        assert offer["count"] == gains.pop(offer["group"])


@settings(max_examples=24)
@example(rows=MIXED)
@given(rows=COUNT_ROWS)
def test_single_years_and_counties_partition_the_subject(rows):
    catalog = _count_catalog(rows)
    topic = browse.CountTopic(("river", "河流"))
    visible = [row for row in rows if _facts(row) is not None]
    for field, column, values in (
        ("time", 1, ("2023", "2024", "2025")),
        ("place", 4, ("63000", "67000")),
    ):
        counts = Counter(row[column] for row in visible)
        total = counts[None]
        with _sealed(catalog):
            for value in values:
                condition = (
                    {"start": value, "end": value}
                    if field == "time"
                    else f"county:{value}"
                )
                state = SearchState.model_validate({field: condition})
                text = _count(state, topic, 1)
                matched, unknown = _numbers(text, 1)
                assert (matched, unknown) == (counts[value], counts[None])
                total += matched
            assert total == _numbers(_count(SearchState(), topic, 1), 1)[0]
