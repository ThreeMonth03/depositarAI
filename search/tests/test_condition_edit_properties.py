"""Generated contracts for structured edits to a committed search."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from search.api.conversation.contract import (
    MAX_CONDITION_YEAR,
    MIN_CONDITION_YEAR,
    ConditionEditRequest,
    SearchState,
    removable_conditions,
)
from search.api.retrieval.schemas import ExtensionCondition, FormatCondition
from search.catalog.spatial import areas
from search.planning.predicates import FORMATS

pytestmark = pytest.mark.integration

YEARS = st.integers(min_value=MIN_CONDITION_YEAR, max_value=MAX_CONDITION_YEAR)
TOPICS = st.sampled_from(("rainfall", "河川水質", "地形圖"))


def apply_edit(state, edit):
    request = ConditionEditRequest(state=state, edit=edit)
    return request.apply_area(request.plan().apply(state))


@settings(max_examples=48, derandomize=True, deadline=None)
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


@settings(max_examples=48, derandomize=True, deadline=None)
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


@settings(max_examples=48, derandomize=True, deadline=None)
@given(
    topic=TOPICS,
    code=st.sampled_from(tuple(sorted(areas()))),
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
