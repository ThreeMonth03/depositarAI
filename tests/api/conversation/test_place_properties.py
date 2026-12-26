"""Generated contracts for administrative and coordinate place resolution."""

from collections import defaultdict

from hypothesis import given, settings
from hypothesis import strategies as st

from depositarai.api.conversation.places.matching import resolve_area
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.catalog import spatial
from depositarai.catalog.regions import lookup_query_place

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


def test_a_short_island_name_with_one_town_needs_no_choice():
    assert resolve_area("找蘭嶼附近的道路") == ("near:10014160", None, ())


@settings(max_examples=40)
@given(town=st.sampled_from(shared_town_names()), data=st.data())
def test_county_qualifier_resolves_one_candidate_of_a_shared_town_name(
    town, data
):
    label, codes = town
    area, _, choices = resolve_area(f"找{label}附近的道路資料")
    assert area is None
    assert choices == lookup_query_place(label)
    assert choices == tuple(sorted(set(choices)))
    # The gazetteer can also register localities that share a town name.
    assert set(codes) <= set(choices)
    code = data.draw(st.sampled_from(codes), label="qualified township")
    nearby = f"找{spatial.area_name(code)}附近的道路資料"
    assert resolve_area(nearby) == (f"near:{code}", None, ())


@settings(max_examples=40)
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
