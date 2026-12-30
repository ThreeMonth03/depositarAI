"""Check relations between searches on invented catalogs, without a model."""

from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from hypothesis import example, given, settings, target
from hypothesis import strategies as st

from depositarai.api.conversation import catalog_counts, planning
from depositarai.api.conversation.catalog_records import Resource
from depositarai.api.conversation.execute import browse, periods
from depositarai.api.conversation.execute.card_order import order_as_shown
from depositarai.api.conversation.file_versions import filename_version
from depositarai.api.conversation.message import MessageReading
from depositarai.api.conversation.turn.ask import Reply
from depositarai.api.conversation.turn.mention_parts import (
    MAX_MENTIONS,
    Mention,
)
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import (
    CountSelection,
    SearchState,
    TurnRequest,
)
from depositarai.api.retrieval import index, query
from depositarai.api.retrieval.conditions import (
    executable_conditions,
    public_conditions,
)
from depositarai.api.shared.config import Settings
from depositarai.api.shared.stages import (
    DatasetSearchExplanation,
    capture_stages,
)
from depositarai.catalog.bundle import CatalogBundle
from depositarai.conditions import index_fields
from depositarai.conditions.clock import normalize_context
from depositarai.conditions.query import supplemental_formats
from depositarai.eligibility import EligibilityError
from tests.support.dataset_fixtures import (
    condition_document,
    csv_context,
    evidence_document,
    formats,
    resource,
    result,
    upload,
)
from tests.support.sealed_catalog_fixture import evaluate

SETTINGS = Settings("a" * 40, "b" * 64, Path("catalog"), Path("unused"))
KINDS = st.sampled_from(("CSV", "PDF", "GPKG"))
YEARS = st.sampled_from((None, "2023", "2024", "2025"))
ROWS = st.lists(
    st.tuples(
        st.lists(st.one_of(st.just(""), KINDS), max_size=3),
        YEARS,
        YEARS,
        st.booleans(),
    ),
    min_size=1,
    max_size=20,
)


def _catalog(rows):
    docs, metadata, withdrawn = [], {}, set()
    for number, (files, start, end, hidden) in enumerate(rows, 1):
        if start and end and start > end:
            start, end = end, start
        meta = condition_document(start, end, formats=files)
        doc = result(number, 1 / number)
        doc.update(
            title=f"River station {number}",
            url=f"https://example.org/dataset/station-{number}",
            resource_formats=meta["resource_formats"],
            resource_count=len(files),
        )
        docs.append(doc)
        key = doc["dataset_id"]
        metadata[key] = meta
        if hidden:
            withdrawn.add(key)
    bundle = CatalogBundle("a" * 64, "b" * 64, tuple(docs), {}, metadata)
    return bundle, withdrawn


@contextmanager
def _sealed(catalog):
    bundle, withdrawn = catalog
    with (
        patch.object(browse, "sealed_bundle", return_value=bundle),
        patch.object(
            browse,
            "area_members",
            side_effect=lambda _, place: index.code_area_members(
                bundle.condition_metadata, place
            ),
        ),
        patch.object(
            browse, "withdrawals", return_value=SimpleNamespace(ids=withdrawn)
        ),
    ):
        yield


def _page(catalog, state, size=20, shown=()):
    request = ConditionEditRequest(
        state=state,
        edit={"op": "repeat"},
        top_k=size,
        previous_dataset_ids=list(shown),
    )
    with _sealed(catalog):
        page = browse.browse_search(SETTINGS, request, state, "a" * 32, None)
    return order_as_shown(page, request.previous_dataset_ids)


def _ids(page):
    return [card.dataset_id for card in page.cards]


def test_browse_offers_more_only_for_another_visible_candidate():
    state = SearchState(browse=True, formats=formats(["CSV"]))
    match = (["CSV"], None, None, False)
    rows = [match] * 10 + [(["CSV"], None, None, True)]
    assert _page(_catalog(rows), state, 10).more_relevant is False
    assert _page(_catalog([*rows, match]), state, 10).more_relevant is True
    unknown = ([""], None, None, False)
    assert _page(_catalog([*rows, unknown]), state, 10).more_relevant is True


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


def _groups(catalog, filters):
    state = SearchState(browse=True, formats=filters)
    page = _page(catalog, state)
    matched = {
        c.dataset_id for c in page.cards if c.condition_status == "match"
    }
    unknown = {
        c.dataset_id for c in page.cards if c.condition_status == "unknown"
    }
    assert len(page.cards) == len(matched) + len(unknown)
    # Check the count before it becomes a sentence in either language.
    with (
        _sealed(catalog),
        patch.object(browse, "_total", wraps=browse._total) as total,
    ):
        browse.count_catalog(
            SETTINGS, state, browse.CountTopic(), "count", 1, "format"
        )
    total.assert_called_once_with(len(matched), len(unknown), "format", 1)
    return matched, unknown


def test_unfiltered_total_uses_the_catalog_size():
    bundle, withdrawn = _catalog([([], None, None, False)] * 20)
    withdrawn.update((bundle.documents[0]["dataset_id"], "absent"))
    with (
        _sealed((bundle, withdrawn)),
        patch.object(
            browse, "_candidates", wraps=browse._candidates
        ) as candidates,
        patch.object(browse, "_total", wraps=browse._total) as total,
    ):
        browse.count_catalog(
            SETTINGS, SearchState(), browse.CountTopic(), "count", 1, ""
        )
    total.assert_called_once_with(19, 0, "", 1)
    candidates.assert_not_called()


def test_a_saved_count_keeps_all_the_prior_filters_and_the_map_origin():
    previous = SearchState.model_validate(
        {
            "topic": "river",
            "time": {"start": "2024", "end": "2024"},
            "publisher": {"include": ["Bay Lab"]},
            "extensions": {"include": ["csv.gz"]},
            "place": "county:67000",
            "place_source": "map",
            "place_anchor": {"key": "county:67000", "source": "turn"},
        }
    )
    count = SearchState(topic="river", formats=formats(["PDF"]))
    saved = catalog_counts._visible_scope(count, previous)
    assert saved == previous.updated({"formats": count.formats})
    # Two separate tests of one field cannot be represented by a single
    # group. Opening the count must never silently choose just one.
    for extra in (
        {"time": {"start": "2023", "end": "2024"}},
        {"publisher": {"include": ["Hill Lab"]}},
        {"extensions": {"include": ["pdf"]}},
        {"place": "county:63000"},
    ):
        assert (
            catalog_counts._visible_scope(count.updated(extra), previous)
            is None
        )


def test_a_missing_subject_only_retries_a_first_search_with_filters():
    query = "CSV, river levels"
    first = planning._Try({})
    reply = Reply(kind="new_search")
    mentions = read_mentions(query)
    start = SearchState()
    assert planning._doubt(reply, first, query, start, mentions)
    for answer, state, message in (
        (reply, SearchState(topic="river"), query),
        (Reply(kind="count"), start, query),
        (reply, start, "river levels"),
        (reply, start, "CSV"),
    ):
        found = read_mentions(message)
        answer = replace(answer, mentions=found)
        assert not planning._doubt(answer, first, message, state, found)


def test_an_unhelpful_retry_cannot_discard_the_original_filter():
    query = "CSV, river levels"
    first = planning._Try({1: "Weather"})
    reply = Reply(kind="new_search", roles={"1": "include"})
    doubt = planning._doubt(
        reply, first, query, SearchState(), read_mentions(query)
    )
    assert planning._spare(reply, doubt, first) == reply


def test_a_classifier_next_to_an_english_word_still_counts_the_catalog():
    request = TurnRequest(query="有幾筆data?")
    reading = MessageReading(request.state, (), False)
    scope = planning.count_scope(request, reading, Reply(kind="count"))
    assert scope == SearchState()


@pytest.mark.parametrize(
    ("query", "topic", "expected"),
    [
        ("How many river datasets?", "river tides", None),
        ("How many data datasets?", "data", "data"),
        ("How many data datasets?", "datasets", None),
        ("How many tide datasets?", "tide data", None),
        ("How many tides tides datasets?", "tides", None),
        ("How many tide datasets?", "tide datasets", "tide"),
        ("How many river datasets do you have?", "rivers", "rivers"),
        ("How many datasets are there about tides?", "tide", "tide"),
        ("How many datasets about tides?", "TIDES", "TIDES"),
        ("How many datasets about tides?", "tides dataset", "tides"),
        ("How many datasets about river tides?", "tides river", "tides river"),
        ("有幾筆臺灣資料？", "台灣", "台灣"),
        ("潮汐資料有多少？", "潮汐", "潮汐"),
        ("潮汐資料共有多少筆？", "潮汐", "潮汐"),
        ("有幾筆潮汐資料集？", "潮汐資料集", "潮汐"),
        ("How many datasets about a.bx?", "a.bx", None),
    ],
)
def test_new_count_scope_checks_every_word(
    query: str, topic: str, expected: str | None
):
    state = SearchState(topic="rain", formats=formats(["PDF"]))
    request = TurnRequest(query=query, state=state)
    reading = MessageReading(state, (), False)
    scope = planning.count_scope(request, reading, Reply("count", topic=topic))
    assert scope == (SearchState(topic=expected) if expected else None)


@pytest.mark.parametrize(
    ("saved", "query", "topic"),
    [
        ("river datasets", "How many river datasets?", "river"),
        ("about river", "How many river datasets?", "river"),
        ("river", "How many datasets about river?", "about river"),
        ("River", "How many river datasets?", "river"),
        ("open data", 'How many datasets about "open data"?', "open data"),
        ("潮汐", "有多少 筆潮汐資料？", "潮汐"),
        ("潮汐", "潮汐有多少 筆？", "潮汐"),
    ],
)
def test_a_repeated_subject_keeps_the_saved_scope(
    saved: str, query: str, topic: str
):
    state = SearchState(topic=saved, formats=formats(["PDF"]))
    request = TurnRequest(query=query, state=state)
    reading = MessageReading(state, (), False)
    scope = catalog_counts._count_decision(
        request, reading, Reply("count", topic=topic)
    )
    assert isinstance(scope, catalog_counts._CountScope)
    assert scope.within == state


def test_a_count_with_an_unwritten_subject_cannot_skip_a_place_choice():
    state = SearchState.model_validate(
        {
            "topic": "rain",
            "place_choices": {
                "Town": {
                    "topic": "rain",
                    "areas": ["county:10002", "county:10004"],
                }
            },
        }
    )
    request = TurnRequest(query="How many tide datasets?", state=state)
    reading = MessageReading(state, (), False)
    plan = Reply("count", topic="tide data")
    assert catalog_counts._count_decision(request, reading, plan) == "refuse"


def test_a_count_cannot_silently_drop_one_of_the_numbered_conditions():
    state = SearchState(topic="river")
    request = TurnRequest(query="How many of these have PDF?", state=state)
    pdf = Mention("formats", "PDF", ("PDF",))
    roles = {str(n): "include" for n in range(1, MAX_MENTIONS + 1)}
    reading = MessageReading(state, (pdf,) * MAX_MENTIONS, False)
    scope = planning.count_scope(request, reading, Reply("count", roles=roles))
    assert scope == SearchState(topic="river", formats=formats(["PDF"]))
    del roles["1"]
    assert (
        planning.count_scope(request, reading, Reply("count", roles=roles))
        is None
    )
    for role in ("remove", "unsure"):
        single = reading._replace(condition_mentions=(pdf,))
        plan = Reply("count", roles={"1": role})
        assert planning.count_scope(request, single, plan) is None
    missing = reading._replace(
        condition_mentions=(Mention("formats", "file", ()),)
    )
    assert catalog_counts._count_decision(request, missing, plan) == "refuse"
    place = Mention("place", "Tainan", ("county:67000",))
    undecided = reading._replace(condition_mentions=(place,))
    assert catalog_counts._count_decision(request, undecided, plan) == "search"
    mixed = reading._replace(condition_mentions=(place, pdf))
    plan = Reply("count", roles={"1": "unsure", "2": "remove"})
    assert catalog_counts._count_decision(request, mixed, plan) == "refuse"


@pytest.mark.parametrize(
    ("query", "topic", "role", "expected"),
    [
        ("農曆2024年有幾筆水質資料集？", "水質", "include", None),
        (
            "How many datasets about river in Tainan?",
            "river in Tainan",
            "include",
            None,
        ),
        ("How many water datasets have CSV?", "water", "topic", None),
        ("How many water datasets not in Taipei?", "water", "exclude", None),
        (
            "How many water datasets near Sun Moon Lake?",
            "water",
            "include",
            SearchState(topic="Sun Moon Lake water", place="near:10008090"),
        ),
        (
            "How many of these have format: PDF?",
            None,
            "only",
            SearchState(topic="water", formats=formats(["PDF"])),
        ),
    ],
)
def test_a_count_needs_every_condition_and_the_whole_subject(
    query, topic, role, expected
):
    state = (
        SearchState(topic="water", formats=formats(["CSV"]))
        if not topic
        else SearchState()
    )
    request = TurnRequest(query=query, state=state)
    reading = MessageReading(state, read_mentions(query), False)
    reply = Reply("count", topic=topic, roles={"1": role})
    assert planning.count_scope(request, reading, reply) == expected


def test_file_editions_keep_a_family_but_cannot_invent_a_date():
    legacy = "2020-01-01"
    name = "tide_２０２４-０２-２９_v1.csv"
    first, tag, family = filename_version(name, legacy)
    assert (first, tag) == ("2024-02-29", "1")
    assert filename_version("tide_v2.csv", legacy) == (legacy, "2", family)
    assert filename_version("tide_2024-01_2024-02.csv", legacy)[0] is None


def test_reference_count_reads_only_the_named_datasets():
    bundle, withdrawn = _catalog([(["CSV"], None, None, False)] * 20)
    keys = list(bundle.by_id)
    withdrawn.add(keys[1])
    topic = browse.CountTopic(
        forms=("unrelated",), reference_ids=(keys[0], keys[1], keys[0])
    )
    state = SearchState(formats=formats(["CSV"]))
    with (
        _sealed((bundle, withdrawn)),
        patch.object(browse, "_total", wraps=browse._total) as total,
        patch.object(
            browse, "condition_parts", wraps=browse.condition_parts
        ) as checks,
    ):
        browse.count_catalog(SETTINGS, state, topic, "count", 1, "reference")
    total.assert_called_once_with(1, 0, "reference", 1)
    checks.assert_called_once()
    assert checks.call_args.args[0] == keys[0]


def test_opening_a_reference_count_keeps_one_card_per_eligible_owner():
    catalog = _catalog([(["CSV"], None, None, False)] * 4)
    bundle, withdrawn = catalog
    first, second, third, _ = bundle.by_id
    withdrawn.add(second)
    topic = browse.CountTopic(
        reference_ids=(first, first, second, "absent", third)
    )
    state = SearchState(topic="report.csv", formats=formats(["CSV"]))
    request = ConditionEditRequest(state=state, edit={"op": "repeat"})
    with _sealed(catalog):
        answer, total = browse.count_catalog(
            SETTINGS, state, topic, "count", 1, "report.csv"
        )
        page, notice = browse.browse_count(
            SETTINGS,
            request,
            CountSelection(
                scope=state,
                forms=[],
                quoted=[],
                reference=True,
                basis="report.csv",
                lang=1,
            ),
            "page",
            None,
            topic,
        )
        assert answer == notice
    assert "2 datasets" in answer
    assert total == len(page.cards) == 2
    assert set(_ids(page)) == {first, third}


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


def test_count_checks_conditions_only_on_topic_matches():
    catalog = _catalog([(["CSV"], None, None, False)] * 20)
    state = SearchState(browse=True, formats=formats(["CSV"]))
    with (
        _sealed(catalog),
        patch.object(
            browse, "condition_parts", wraps=browse.condition_parts
        ) as checks,
    ):
        browse.count_catalog(
            SETTINGS,
            state,
            browse.CountTopic(("station 19",)),
            "count",
            1,
            "",
        )
    assert checks.call_count == 1


def test_a_withdrawn_record_in_the_explanation_never_counts():
    catalog = _catalog(
        [(["CSV"], None, None, True), (["CSV"], None, None, False)]
    )
    key = next(iter(catalog[1]))
    catalog[0].by_id[key].update(content="", important_content="")
    state = SearchState(browse=True, formats=formats(["CSV"]))
    with _sealed(catalog), capture_stages(True) as trace:
        target = DatasetSearchExplanation(key)
        trace.explanation = target
        _, total = browse.count_catalog(
            SETTINGS, state, browse.CountTopic(), "count", 1, "CSV"
        )
    assert total == 1
    assert target.withdrawn
    assert target.counted is None
    assert target.parts == {"formats": "match"}


def _edit(state, edit):
    request = ConditionEditRequest(state=state, edit=edit)
    return request.plan().apply(state)


@settings(max_examples=24)
@example(
    rows=[
        (["CSV"], None, None, False),
        (["PDF"], None, None, False),
        ([""], None, None, False),
        (["CSV"], None, None, True),
    ],
    kind="CSV",
)
@given(rows=ROWS, kind=KINDS)
def test_opposites_partition_the_catalog_with_unknowns_counted_once(
    rows, kind
):
    catalog = _catalog(rows)
    universe = set(_ids(_page(catalog, SearchState(browse=True))))
    yes, unknown = _groups(catalog, formats([kind]))
    no, missing = _groups(catalog, formats(exclude=[kind]))
    assert missing == unknown
    assert yes | no | unknown == universe
    assert len(yes) + len(no) + len(unknown) == len(universe)
    assert universe == set(catalog[0].by_id) - catalog[1]


@settings(max_examples=24)
@given(rows=ROWS, kind=KINDS)
def test_edits_commute_and_undo_across_browse_and_index(rows, kind):
    catalog = _catalog(rows)
    base = SearchState(browse=True)
    year = {
        "op": "add",
        "value": {"group": "time", "start_year": 2024, "end_year": 2024},
    }
    file = {
        "op": "add",
        "value": {"group": "formats_include", "values": [kind], "mode": "any"},
    }
    single = _edit(base, file)
    both = _edit(single, year)
    before = _ids(_page(catalog, single))
    narrowed = _ids(_page(catalog, both))
    assert set(narrowed) <= set(before)
    assert _ids(_page(catalog, _edit(_edit(base, year), file))) == narrowed
    restored = _edit(both, {"op": "remove", "group": "time"})
    assert _ids(_page(catalog, restored)) == before

    bundle, withdrawn = catalog
    conditions = executable_conditions(public_conditions(both.model_dump()))
    keys = [
        key
        for key, meta in bundle.condition_metadata.items()
        if kind in supplemental_formats(meta)
    ]
    clause = query.condition_filter(conditions, format_keys={kind: keys})
    kept = set()
    for key, meta in bundle.condition_metadata.items():
        fields = index_fields.metadata(meta, bundle.bundle_id)
        flat = {
            f"{index_fields.FIELD}.{name}": v for name, v in fields.items()
        }
        if key not in withdrawn and evaluate(clause, flat | {"_id": key}):
            kept.add(key)
    assert kept == set(narrowed)


@settings(max_examples=24)
@example(
    rows=[(["CSV"], None, None, False)] * 10
    + [([""], None, None, False)] * 10,
    kind="CSV",
    size=10,
)
@given(rows=ROWS, kind=KINDS, size=st.integers(1, 10))
def test_load_more_extends_a_frozen_browse_order(rows, kind, size):
    catalog = _catalog(rows)
    state = SearchState(browse=True, formats=formats([kind]))
    first = _ids(_page(catalog, state, size))
    more = _ids(_page(catalog, state, 2 * size, first))
    page = _page(catalog, state)
    whole = _ids(page)
    # Reward a full first page followed by unknowns, with the change of
    # status at the page break. Empty pages should score poorly.
    matches = page.condition_counts.match
    unknowns = page.condition_counts.unknown
    target(min(matches, unknowns, size) - abs(matches - size))
    assert len(more) == len(set(more))
    assert first == whole[:size]
    assert more == whole[: 2 * size]


def test_a_nested_period_does_not_shorten_the_years_in_a_count():
    catalog = _catalog(
        [([], "2019", "2024", False), ([], "2020", "2021", False)]
    )
    with _sealed(catalog):
        answer, count = browse.count_catalog(
            SETTINGS, SearchState(), browse.CountTopic(), "years", 1, ""
        )
    assert count == 2
    assert "2019–2024" in answer


def test_only_confirmed_rows_supply_years_and_publisher_totals():
    catalog = _catalog(
        [(["CSV"], "2020", "2020", False)] * 3
        + [([""], "2021", "2021", False)]
    )
    records = catalog[0].condition_metadata.values()
    for row, name in zip(records, ("A", "A", "B", "C"), strict=True):
        row["publisher"] = [name]
    state = SearchState(browse=True, formats=formats(["CSV"]))
    with _sealed(catalog):
        for kind, kept, absent in (
            ("years", "2020", "2021"),
            ("top_publisher", "A (2)", "B"),
        ):
            answer, count = browse.count_catalog(
                SETTINGS, state, browse.CountTopic(), kind, 1, "CSV"
            )
            assert count == 3 and kept in answer and absent not in answer


def test_ten_groups_fit_without_a_truncation_notice():
    rows = [([], str(y), str(y), False) for y in range(2000, 2020, 2)]
    catalog = _catalog([*rows, rows[0]])
    for i, row in enumerate(catalog[0].condition_metadata.values()):
        row["publisher"] = [f"Lab {i}"] if i < 10 else []
    with _sealed(catalog):
        for kind in ("years", "top_publisher"):
            answer, _ = browse.count_catalog(
                SETTINGS, SearchState(), browse.CountTopic(), kind, 1, ""
            )
            assert "first 10" not in answer
            assert ("2018" if kind == "years" else "Lab 9") in answer


def test_a_restored_record_invalidates_the_count_and_its_page():
    catalog = _catalog([(["CSV"], None, None, False)] * 2)
    state = SearchState(browse=True)
    request = ConditionEditRequest(state=state, edit={"op": "repeat"})
    topic = browse.CountTopic(("River",))
    hidden = SimpleNamespace(ids={next(iter(catalog[0].by_id))})
    visible = SimpleNamespace(ids=set())
    with (
        _sealed(catalog),
        patch.object(browse, "withdrawals", side_effect=[hidden, visible]),
        pytest.raises(EligibilityError),
    ):
        browse.count_catalog(
            SETTINGS, state, browse.CountTopic(), "count", 1, ""
        )
    with (
        _sealed(catalog),
        patch.object(browse, "withdrawals", side_effect=[hidden, visible]),
        pytest.raises(EligibilityError),
    ):
        browse.count_catalog(SETTINGS, state, topic, "count", 1, "River")
    with (
        _sealed(catalog),
        patch.object(
            browse, "withdrawals", side_effect=[hidden, visible, visible]
        ),
    ):
        assert (
            browse.browse_count(
                SETTINGS,
                request,
                CountSelection(
                    scope=state,
                    forms=["River"],
                    quoted=[],
                    reference=False,
                    basis="River",
                    lang=1,
                ),
                "test",
                None,
                topic,
            )
            is None
        )


def test_count_rechecks_each_snapshot_component_independently():
    catalog = _catalog([(["CSV"], None, None, False)] * 3)
    bundle, excluded = catalog
    first, second, third = bundle.by_id
    bundle.by_id[first]["metadata_modified"] = "2026-10-01T00:00:00"
    state = SearchState(topic="River", formats=formats(["CSV"]))
    request = ConditionEditRequest(state=state, edit={"op": "repeat"}, top_k=2)
    selection = CountSelection(
        scope=state,
        forms=["River"],
        reference=False,
        quoted=[],
        basis="CSV",
        lang=1,
    )
    topic = browse.CountTopic(selection.forms)
    with _sealed(catalog):
        scan = browse.scan_count(
            SETTINGS,
            state,
            topic,
            browse.CountSummary("count", 1, "CSV"),
            limit=2,
        )
        assert scan.identifiers == [first, third]
        assert scan.confirmed == 3
        assert scan.excluded == excluded

    changed = replace(
        bundle, manifest_sha256="c" * 64, documents=bundle.documents[1:]
    )
    for later in ((changed, set()), (bundle, {first})):
        with _sealed(later):
            page, notice = browse.browse_count(
                SETTINGS, request, selection, "test", None, topic, scan
            )
        assert _ids(page) == [third, second]
        assert page.condition_counts.match == page.candidate_count == 2
        assert not page.more_relevant
        assert notice == "2 datasets match: CSV."
        assert page.filter_scope == "catalog_selection"


def test_a_count_uses_the_requested_area_even_if_a_search_would_prefer_it():
    bundle, withdrawn = _catalog([(["CSV"], None, None, False)] * 2)
    first, second = bundle.by_id
    bundle.condition_metadata[first]["extent"] = {
        "provenance": "inferred_region",
        "codes": ["67000310"],
    }
    bundle.condition_metadata[second]["extent"] = {
        "provenance": "inferred_region",
        "codes": ["63000010"],
    }
    state = SearchState(topic="river", place="prefer:67000")
    with _sealed((bundle, withdrawn)):
        scan = browse.scan_count(
            SETTINGS,
            state,
            browse.CountTopic(("river",)),
            browse.CountSummary("count", 1, "Tainan"),
            limit=2,
        )
        assert scan.identifiers == [first]
        assert scan.confirmed == 1


def test_empty_groups_cannot_supply_a_publisher_or_year():
    catalog = _catalog([(["PDF"], "2020", "2020", False)])
    state = SearchState(browse=True, formats=formats(["CSV"]))
    with _sealed(catalog):
        for kind in ("count", "years", "top_publisher"):
            answer, total = browse.count_catalog(
                SETTINGS, state, browse.CountTopic(), kind, 1, "CSV"
            )
            assert total == 0
            assert answer == "No dataset matches: CSV."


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
    assert card.format_match.name == name
    assert card.format_match.reason == "read"
    assert [file.name for file in card.matched_resources] == [name]


def test_an_unknown_only_page_keeps_the_warning():
    catalog = _catalog([([""], None, None, False)])
    page = _page(catalog, SearchState(browse=True, formats=formats(["CSV"])))
    assert page.condition_counts.unknown == 1
    assert "unknown_condition_results_retained" in page.warnings


def test_an_unavailable_previous_area_cannot_be_dropped_from_a_count():
    catalog = _catalog([(["CSV"], None, None, False)])
    previous = SearchState(topic="river", place="county:67000")
    state = SearchState(
        browse=True, place=previous.place, formats=formats(["CSV"])
    )
    request = ConditionEditRequest(state=state, edit={"op": "repeat"})
    with (
        _sealed(catalog),
        patch.object(browse, "area_members", side_effect=ValueError),
    ):
        count = CountSelection(
            scope=state,
            forms=["river"],
            quoted=[],
            reference=False,
            basis="format CSV",
            lang=1,
        )
        assert (
            browse.browse_count(
                SETTINGS,
                request,
                count,
                "test",
                None,
                browse.CountTopic(count.forms),
            )
            is None
        )
    with (
        _sealed(catalog),
        patch.object(browse, "area_members", side_effect=ValueError),
        pytest.raises(EligibilityError),
    ):
        browse.count_catalog(
            SETTINGS,
            SearchState(browse=True, formats=formats(["CSV"])),
            browse.CountTopic(),
            "count",
            1,
            "format CSV",
            within=previous,
        )


@pytest.mark.parametrize(
    "question", ["rain_2022.csv 的下一年", "next year after rain_2022.csv"]
)
def test_a_named_file_sets_the_base_year(question):
    rows = [
        Resource(
            f"rain_{year}.csv",
            "CSV",
            None,
            False,
            "",
            "",
            "",
            None,
            str(year),
            None,
            "rain",
        )
        for year in (2022, 2023, 2024)
    ]
    record = {"temporal": {"start": "2024", "end": "2024"}}
    direction = periods.adjacent_request(question)
    assert direction is not None
    assert periods.adjacent_resources(
        question, rows, record, [], *direction
    ) == [(rows[1], "version_date")]
    for side in ("start", "end"):
        partial = {"temporal": {side: "2023"}}
        assert periods.adjacent_resources(
            "previous year", rows, partial, [], -1, "year"
        ) == [(rows[1], "version_date")]

    rows = [
        replace(
            rows[0], name=f"{name}_{day}.csv", version_date=day, family=name
        )
        for name, day in (
            ("rain", "2024-01-01"),
            ("rain", "2024-01-03"),
            ("tide", "2024-01-01"),
            ("tide", "2024-01-02"),
        )
    ]
    assert periods.adjacent_resources(
        "next period after rain_2024-01-01.csv", rows, {}, [], 1, "period"
    ) == [(rows[1], "version_date")]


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
