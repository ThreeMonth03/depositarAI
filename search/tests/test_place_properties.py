"""Generated contracts for administrative and coordinate place resolution."""

from collections import defaultdict

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from search.api.conversation.places import (
    area_includes,
    area_label,
    named_area,
    resolve_area,
    supported_anchor,
)
from search.api.conversation.wire_types import TurnRequest
from search.catalog import spatial
from search.catalog.regions import lookup_query_place

pytestmark = pytest.mark.integration

AREA_CODES = tuple(sorted(spatial.areas()))
TOWN_CODES = tuple(code for code in AREA_CODES if len(code) == 8)
REGIONS = tuple(sorted(spatial.regions()))
SPACE = st.sampled_from(("", " ", "\t", "　", " 　"))
FULL_WIDTH = str.maketrans(
    {
        char: chr(ord(char) + 0xFEE0)
        for char in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    }
    | {" ": "　"}
)


def shared_town_names():
    codes_by_name = defaultdict(list)
    for code in TOWN_CODES:
        codes_by_name[spatial.areas()[code][0]].append(code)
    return tuple(
        (name, tuple(codes))
        for name, codes in sorted(codes_by_name.items())
        if len(codes) > 1
    )


@settings(max_examples=64, derandomize=True, deadline=None)
@given(code=st.sampled_from(AREA_CODES), use_tai=st.booleans())
def test_canonical_administrative_names_resolve_back_to_their_codes(
    code, use_tai
):
    label = spatial.area_name(code)
    if use_tai:
        label = label.replace("臺", "台")
    area, choices = named_area(label, "area")
    assert (area, choices) == (f"county:{code}", ())
    assert supported_anchor(area) == area


@settings(max_examples=40, derandomize=True, deadline=None)
@given(town=st.sampled_from(shared_town_names()), data=st.data())
def test_county_qualifier_resolves_one_candidate_of_a_shared_town_name(
    town, data
):
    label, codes = town
    pending = f"找{label}附近的道路資料"
    area, _, choices = resolve_area(pending)
    assert area is None
    assert choices == lookup_query_place(label)
    assert choices == tuple(sorted(set(choices)))
    # The gazetteer can also register localities that share a town name.
    assert set(codes) <= set(choices)
    code = data.draw(st.sampled_from(codes), label="qualified township")
    assert resolve_area(spatial.area_name(code), pending) == (
        f"near:{code}",
        None,
        (),
    )


@settings(max_examples=64, derandomize=True, deadline=None)
@given(
    code=st.sampled_from(TOWN_CODES),
    region=st.sampled_from(REGIONS),
)
def test_region_and_county_containment_follow_the_township_hierarchy(
    code, region
):
    county, _, _ = resolve_area(f"{spatial.area_name(code[:5])}附近")
    region_area, omitted, choices = resolve_area(f"臺灣{region}雨量")
    assert county == f"near:{code[:5]}"
    assert (region_area, omitted, choices) == (f"region:{region}", None, ())

    town_filter, county_filter = f"county:{code}", f"county:{code[:5]}"
    assert area_includes(county, county_filter)
    assert area_includes(county_filter, town_filter)
    belongs = code[:5] in spatial.regions()[region]
    assert area_includes(region_area, town_filter) == belongs
    assert area_includes(region_area, county_filter) == belongs


@settings(max_examples=24, derandomize=True, deadline=None)
@given(
    radii=st.tuples(
        st.integers(min_value=1, max_value=80),
        st.integers(min_value=1, max_value=80),
    )
)
def test_same_center_radius_order_respects_the_search_cap(radii):
    small, large = sorted(radii)
    inner = resolve_area(f"座標 (25.05, 121.5) 半徑 {small} 公里")
    outer = resolve_area(f"座標 (25.05, 121.5) 半徑 {large} 公里")
    low = min(small, spatial.MAX_RADIUS_KM)
    high = min(large, spatial.MAX_RADIUS_KM)
    assert inner == (f"radius:121.5000000,25.0500000,{low:.6f}", None, ())
    assert outer == (f"radius:121.5000000,25.0500000,{high:.6f}", None, ())
    assert supported_anchor(inner[0]) == inner[0]
    assert supported_anchor(outer[0]) == outer[0]
    assert area_includes(outer[0], inner[0])
    assert area_includes(inner[0], outer[0]) == (low == high)


@settings(max_examples=48, derandomize=True, database=None)
@given(
    place=st.sampled_from(
        (
            ("Taipei City", "臺北市"),
            ("New Taipei", "新北市"),
            ("Hsinchu County", "新竹縣"),
            ("Hsinchu City", "新竹市"),
            ("Chiayi County", "嘉義縣"),
            ("Chiayi City", "嘉義市"),
            ("Matsu", "連江縣"),
            ("Kinmen", "金門縣"),
        )
    ),
    left=SPACE,
    right=SPACE,
)
def test_padded_and_full_width_aliases_resolve_to_the_canonical_area(
    place, left, right
):
    alias, canonical = place
    key, choices = named_area(canonical, "area")
    assert key is not None
    assert choices == ()
    assert area_label(key) == canonical

    for name in (canonical, alias, alias.translate(FULL_WIDTH)):
        request = TurnRequest(query=f"{left}{name}{right}")
        assert named_area(request.query, "area") == (key, ())


@settings(max_examples=40, derandomize=True, database=None)
@given(
    location=st.sampled_from(
        (
            "臺灣西部",
            "日本北部",
            "加拿大東部",
            "花蓮南部",
            "臺灣北部和臺灣南部",
        )
    ),
    topic=st.sampled_from(("水文資料", "潮汐觀測", "道路資料")),
    left=SPACE,
    right=SPACE,
)
def test_unsupported_directional_regions_are_reported_as_omitted(
    location, topic, left, right
):
    request = TurnRequest(query=f"{left}找{location}的{topic}{right}")
    omitted = "西部" if location == "臺灣西部" else "地區篩選"
    assert resolve_area(request.query) == (None, omitted, ())
