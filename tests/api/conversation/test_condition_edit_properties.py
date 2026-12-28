"""Generated contracts for structured edits to a committed search."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from depositarai.api.conversation.wire.condition_edits import (
    MAX_CONDITION_YEAR,
    MIN_CONDITION_YEAR,
    ConditionEditRequest,
    removable_conditions,
)
from depositarai.api.conversation.wire.public_replies import OverviewRequest
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval.schemas import (
    ExtensionCondition,
    FormatCondition,
)
from depositarai.api.shared.dates import Interval
from depositarai.catalog.spatial import areas
from depositarai.conditions.predicates import FORMATS
from tests.support.dataset_fixtures import IDS

YEARS = st.integers(min_value=MIN_CONDITION_YEAR, max_value=MAX_CONDITION_YEAR)
TOPICS = st.sampled_from(("rainfall", "河川水質", "地形圖"))
AREA_CODES = st.sampled_from(tuple(sorted(areas())))


def apply_edit(state, edit):
    request = ConditionEditRequest(state=state, edit=edit)
    return request.plan().apply(state)


def test_adding_a_format_keeps_the_groups_existing_mode():
    state = SearchState(
        topic="rainfall",
        formats=FormatCondition(mode="all", include=["CSV", "PDF"]),
    )
    edit = {
        "op": "add",
        "value": {
            "group": "formats_include",
            "mode": "any",
            "values": ["ZIP"],
        },
    }
    assert apply_edit(state, edit).formats == FormatCondition(
        mode="all", include=["CSV", "PDF", "ZIP"]
    )


def test_a_month_or_a_day_stays_exact_beside_a_year():
    state = SearchState(topic="rain")
    years = {"group": "time", "start_year": 2024, "end_year": 2025}
    period = {"start": "2024-02", "end": "2025-03-15"}
    edit = {"op": "add", "value": {**years, "period": period}}
    assert apply_edit(state, edit).time == Interval(**period)
    for wrong in ({"start": "2023-02"}, {"end": None}):
        value = {**years, "period": {**period, **wrong}}
        with pytest.raises(ValidationError):
            apply_edit(state, {"op": "add", "value": value})


@settings(max_examples=48)
@given(
    topic=TOPICS,
    years=st.tuples(YEARS, YEARS),
    open_end=st.sampled_from(("neither", "start", "end")),
    formats=st.lists(
        st.sampled_from(FORMATS), min_size=1, max_size=4, unique=True
    ),
)
def test_adding_and_removing_time_restores_state_and_commutes_with_formats(
    topic, years, open_end, formats
):
    state = SearchState(topic=topic)
    first, last = sorted(years)
    time = {
        "op": "add",
        "value": {
            "group": "time",
            "start_year": None if open_end == "start" else first,
            "end_year": None if open_end == "end" else last,
        },
    }
    files = {
        "op": "add",
        "value": {
            "group": "formats_include",
            "mode": "any",
            "values": formats,
        },
    }
    with_files = apply_edit(state, files)
    with_both = apply_edit(with_files, time)
    assert with_both == apply_edit(apply_edit(state, time), files)
    assert with_both.time is not None
    assert with_both.formats == FormatCondition(include=formats)
    assert apply_edit(with_both, {"op": "remove", "group": "time"}) == (
        with_files
    )
    assert state == SearchState(topic=topic)


@settings(max_examples=48)
@given(
    topic=TOPICS,
    formats=st.lists(
        st.sampled_from(FORMATS), min_size=2, max_size=8, unique=True
    ),
    mode=st.sampled_from(("any", "all")),
)
def test_disjoint_format_groups_commute_and_can_be_removed_independently(
    topic, formats, mode
):
    state = SearchState(
        topic=topic, extensions=ExtensionCondition(include=["csv.gz"])
    )
    middle = len(formats) // 2
    allowed, blocked = formats[:middle], formats[middle:]
    include = {
        "op": "add",
        "value": {"group": "formats_include", "mode": mode, "values": allowed},
    }
    exclude = {
        "op": "add",
        "value": {"group": "formats_exclude", "values": blocked},
    }
    with_include, with_exclude = (
        apply_edit(state, include),
        apply_edit(state, exclude),
    )
    with_both = apply_edit(with_include, exclude)
    assert with_both == apply_edit(with_exclude, include)
    assert with_both.formats == FormatCondition(
        mode=mode, include=allowed, exclude=blocked
    )
    assert (
        apply_edit(with_both, {"op": "remove", "group": "formats_include"})
        == with_exclude
    )
    assert (
        apply_edit(with_both, {"op": "remove", "group": "formats_exclude"})
        == with_include
    )
    assert (
        apply_edit(with_include, {"op": "remove", "group": "formats_include"})
        == state
    )


@settings(max_examples=48)
@given(
    topic=TOPICS,
    code=AREA_CODES,
    group=st.sampled_from(
        (
            "publisher_include",
            "publisher_exclude",
            "data_type_include",
            "data_type_exclude",
            "language_include",
            "language_exclude",
        )
    ),
)
def test_map_and_catalog_edits_commute_and_remove_back_to_the_saved_state(
    topic, code, group
):
    state = SearchState(topic=topic, formats=FormatCondition(exclude=["PDF"]))
    area, values = f"county:{code}", ["Example catalog value"]
    place = {"op": "add", "value": {"group": "place", "area": area}}
    catalog = {"op": "add", "value": {"group": group, "values": values}}
    with_place = apply_edit(state, place)
    with_catalog = apply_edit(state, catalog)
    with_both = apply_edit(with_place, catalog)
    assert with_both == apply_edit(with_catalog, place)
    assert with_both.place == area
    assert set(removable_conditions(with_both)) == {
        "formats_exclude",
        "place",
        group,
    }
    assert (
        apply_edit(with_both, {"op": "remove", "group": group}) == with_place
    )
    assert apply_edit(with_place, {"op": "remove", "group": "place"}) == state


@settings(max_examples=48)
@given(
    topic=TOPICS,
    code=AREA_CODES,
    values=st.lists(
        st.sampled_from(FORMATS), min_size=3, max_size=3, unique=True
    ),
    group=st.sampled_from(("formats_include", "formats_exclude")),
    mode=st.sampled_from(("any", "all")),
)
def test_updating_a_format_group_and_restoring_it_preserves_other_conditions(
    topic, code, values, group, mode
):
    old, new, kept = values
    original = FormatCondition(mode=mode, include=[old], exclude=[kept])
    changed = FormatCondition(mode="any", include=[new], exclude=[kept])
    forward = {"group": group, "mode": "any", "values": [new]}
    inverse = {"group": group, "mode": mode, "values": [old]}
    if group == "formats_exclude":
        original = FormatCondition(mode=mode, include=[kept], exclude=[old])
        changed = FormatCondition(mode=mode, include=[kept], exclude=[new])
        del forward["mode"], inverse["mode"]
    state = SearchState(
        topic=topic,
        time=Interval(start="2000-02", end=None),
        place=f"county:{code}",
        formats=original,
        extensions=ExtensionCondition(include=["csv.gz"]),
    )
    before = state.model_dump()
    updated = apply_edit(state, {"op": "update", "value": forward})
    assert updated == state.model_copy(update={"formats": changed})
    restored = apply_edit(updated, {"op": "update", "value": inverse})
    assert restored.model_dump() == before
    assert state.model_dump() == before


@settings(max_examples=32)
@given(
    topic=TOPICS,
    code=AREA_CODES,
    years=st.lists(YEARS, min_size=2, max_size=2, unique=True),
    open_end=st.booleans(),
)
def test_updating_time_and_reapplying_the_saved_bound_is_an_inverse(
    topic, code, years, open_end
):
    old, new = years
    start = old if open_end else None
    end = None if open_end else old
    value = {"group": "time", "start_year": start, "end_year": end}
    state = SearchState(
        topic=topic,
        time=Interval(
            start=f"{old}-01-01" if open_end else None,
            end=None if open_end else f"{old}-12-31",
        ),
        place=f"county:{code}",
        formats=FormatCondition(include=["PDF"]),
    )
    field = "start_year" if open_end else "end_year"
    updated = apply_edit(
        state, {"op": "update", "value": {**value, field: new}}
    )
    expected = Interval(
        start=f"{new}-01-01" if open_end else None,
        end=None if open_end else f"{new}-12-31",
    )
    assert updated == state.model_copy(update={"time": expected})
    assert apply_edit(updated, {"op": "update", "value": value}) == state


def test_the_previous_message_is_read_like_a_typed_one():
    def more(message):
        return ConditionEditRequest(
            state=SearchState(topic="Nova"),
            edit={"op": "repeat"},
            previous_message=message,
        )

    typed = " Ｎｏｖａ  5.0,\tnot ４.２ "
    assert more(typed).message == "Nova 5.0, not 4.2"
    assert more(typed).message == TurnRequest(query=typed).message
    for invalid in ("  ", "Nova\u200b"):
        with pytest.raises(ValueError, match="query"):
            more(invalid)


@pytest.mark.parametrize(
    ("model", "field", "fields"),
    [
        (TurnRequest, "record_question", {"query": "water"}),
        (
            ConditionEditRequest,
            "previous_message",
            {"state": SearchState(topic="water"), "edit": {"op": "repeat"}},
        ),
        (
            OverviewRequest,
            "submitted_query",
            {
                "query": "water",
                "catalog_manifest_sha256": "b" * 64,
                "dataset_ids": IDS[:1],
            },
        ),
    ],
)
def test_optional_questions_share_the_strict_query_check(model, field, fields):
    for raw, expected in ((None, None), (" Ａ  B ", "A B")):
        request = model.model_validate({**fields, field: raw})
        assert getattr(request, field) == expected
    # Pasted messages may lose invisible characters. Saved questions may not.
    with pytest.raises(ValueError, match="query invisible characters"):
        model.model_validate({**fields, field: "water\u200b"})
