"""Generated contracts for administrative and coordinate place resolution."""

import unicodedata
from collections import defaultdict

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from depositarai.api.conversation.overview.evidence import _scoped_evidence
from depositarai.api.conversation.places import names
from depositarai.api.conversation.places.matching import (
    _nearest_as_nearby,
    administrative_spans,
    resolve_area,
    stated_places,
)
from depositarai.api.conversation.places.romanizations import _CODES
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.subjects import without_area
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


def test_a_record_can_name_a_town_without_its_suffix():
    assert list(administrative_spans("南竿", record=True)) == [
        (0, 2, "town", ("09007010",))
    ]


def test_the_same_place_names_are_masked_once_per_turn(monkeypatch):
    masked = []
    mask = names.mask_historical_places

    def counted(text, pattern):
        masked.append(text)
        return mask(text, pattern)

    monkeypatch.setattr(names, "mask_historical_places", counted)
    question = "找台北市的水質資料"
    for expected in (1, 2):
        assert read_mentions(question)[0].values == ("county:63000",)
        assert masked.count(question) == expected


def test_a_long_list_of_regions_is_read_once_for_foreign_names(monkeypatch):
    read = []
    foreign_areas = names.foreign_areas

    def counted(text):
        read.append(text)
        return foreign_areas(text)

    monkeypatch.setattr(names, "foreign_areas", counted)
    text = "本島北部的" * 400 + "日本和南部，南部"
    spans = administrative_spans(text, record=True)
    regions = [codes for *_, kind, codes in spans if kind == "region"]
    assert regions == [("北部",)] * 400 + [("南部",)]
    assert sum(map(len, read)) <= 2 * len(text)


@pytest.mark.parametrize(
    ("notes", "expected"),
    (
        ("日本東部的南部", []),
        ("日本東部大學的南部", ["南部"]),
        ("花東Japan 南部", ["東部", "南部"]),
        ("日本，南部", ["南部"]),
    ),
)
def test_a_region_is_abroad_after_a_foreign_name(notes, expected):
    spans = administrative_spans(notes, record=True)
    assert [codes for *_, codes in spans] == [(name,) for name in expected]


def test_a_place_needs_only_the_word_before_it(monkeypatch):
    searched = []

    class Prefix:
        def search(self, text, start, end):
            searched.append(text[start:end].rstrip())
            return prefix.search(text, start, end)

    prefix = names._LITERAL_NAME_PREFIX
    monkeypatch.setattr(names, "_LITERAL_NAME_PREFIX", Prefix())
    notes = "資料提到" + " " * 40
    town = len(notes), len(notes) + 2
    assert names.is_proper_name(f"{notes}板橋的水質", town)
    notes = "板橋的水質，" * 40
    town = len(notes), len(notes) + 2
    assert not names.is_proper_name(f"{notes}板橋的水質", town)
    assert max(map(len, searched)) <= 16


def test_a_record_gives_a_repeated_place_once():
    record = {"title": "北部水質", "description": "北部，板橋區，" * 40}
    places = [place.name for place, _ in _scoped_evidence(record, ())]
    assert places == ["北部", "北部", "板橋區"]


def test_near_one_city_does_not_include_the_ambiguous_name():
    city, ambiguous = read_mentions("新竹市附近，新竹")
    assert city.cue == "nearby"
    assert ambiguous.cue == ""


def test_a_language_after_in_cannot_be_an_unknown_place():
    (item,) = read_mentions("Rainfall in English")
    assert (item.field, item.values) == ("language", ("eng",))


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("Taibei", "63000"),
        ("New-Taipei", "65000"),
        ("T’ai-pei City", "63000"),
        ("T‘ai-pei", "63000"),
        ("Tʻai-pei", "63000"),
        ("T'ai‐pei", "63000"),
        ("T'ai‑pei", "63000"),
        ("T'ai–pei", "63000"),
        ("T'aipei", "63000"),
        ("Gaoxiong", "64000"),
        ("Gaosyong City", "64000"),
        ("Kao-hsiung", "64000"),
        ("Jilong", "10017"),
        ("Xinzhu City", "10018"),
        ("Hsin-ch'u County", "10004"),
        ("Jiayi County", "10010"),
        ("Jiayi City", "10020"),
        ("Pingdong County", "10013"),
        ("Danshuei District", "65000100"),
        ("Pan-ch'iao District", "65000010"),
    ],
)
def test_alternate_spelling_keeps_the_span_and_area(name, code):
    assert resolve_area(name)[0] == f"prefer:{code}"
    query = f"water quality near {name}, Taiwan"
    assert resolve_area(query)[0] == f"near:{code}"
    (place,) = read_mentions(query)
    assert (place.text, place.values, place.cue) == (
        unicodedata.normalize("NFKC", name),
        (f"county:{code}",),
        "nearby",
    )


@pytest.mark.parametrize(
    "query",
    [
        "Xinzhu",
        "Jiayi",
        "Zhongshan District",
        "Daan District",
        "Taipei County",
        "Taibei County",
        "near Taibei Township",
        "near Danshui Township",
        "Taipei, Japan",
        "臺北，日本",
        "Tamsui River",
        "Taibei City Government",
        '"Gaoxiong"',
        "abcTaibei",
    ],
)
def test_an_ambiguous_or_embedded_name_does_not_pin_an_area(query):
    assert resolve_area(query)[0] is None
    assert not any(
        m.values for m in read_mentions(query) if m.field == "place"
    )


@pytest.mark.parametrize(
    "query",
    [
        "papers by Chung-li Wu",
        "photos by Jin-men Lee",
        "Chi-Lung Wang",
        "Hsinchuang High School",
        "Zuoying Naval Base",
        "only Taibei University",
        "water quality in Taibei University",
        "water quality in Tamsui River",
    ],
)
def test_a_longer_name_is_not_a_place_filter(query):
    for text in (query, query.lower()):
        assert resolve_area(text) == (None, None, ())
        assert not read_mentions(text)
        assert without_area(text, "county:63000") == text


@pytest.mark.parametrize(
    "query",
    [
        "not Taipei or Tainan",
        "not Taipei and Tainan",
        "neither Taipei nor Tainan",
        "not Taibei or Tainan",
        "not Taipei or Taibei",
    ],
)
def test_an_exclusion_applies_to_both_places(query):
    assert [m.cue for m in read_mentions(query)] == ["exclude", "exclude"]


def test_an_alternate_place_can_still_qualify_a_topic():
    assert resolve_area("Danshui water quality")[0] == "prefer:65000100"
    (place,) = read_mentions("only Taibei")
    assert place.cue == "only"
    assert place.values == ("county:63000",)


def test_alternative_names_keep_their_own_roles():
    places = read_mentions("only Jilong, not Gaoxiong")
    assert [(m.text, m.cue) for m in places] == [
        ("Jilong", "only"),
        ("Gaoxiong", "exclude"),
    ]


def test_each_spelling_names_one_current_area_outside_the_official_names():
    for name, code in _CODES.items():
        assert code in AREA_CODES
        assert not lookup_query_place(name)
        assert resolve_area(f"near {name}") == (f"near:{code}", None, ())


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


@pytest.mark.parametrize(
    ("query", "cues"),
    [
        ("臺北，臺北不要", ["exclude"]),
        ("Taipei, Taipei not wanted", ["exclude"]),
        ("Taipei, neither Taipei nor Yilan", ["exclude", "exclude"]),
        ("臺北，臺北和花蓮都不要", ["exclude", "exclude"]),
        ("Taipei, Taipei and Hualien not wanted", ["exclude", "exclude"]),
        ("臺北，臺北市政府的不要", [""]),
        ("Taipei, not Taipei City Government", [""]),
    ],
)
def test_a_later_refusal_of_a_repeated_place_counts(query, cues):
    assert [m.cue for m in read_mentions(query)] == cues


@pytest.mark.parametrize("query", ["只要臺北市附近", "only Taipei nearby"])
def test_nearby_with_only_still_includes_neighbours(query):
    (place,) = read_mentions(query)
    assert place.cue == "nearby"


@pytest.mark.parametrize(
    ("text", "area"),
    [
        ("大漢溪附近", None),
        ("板橋區大漢溪附近", "prefer:65000010"),
        ("新北市板橋區大漢溪附近", "prefer:65000010"),
        ("板橋區的大漢溪附近", "prefer:65000010"),
        ("新北市大漢溪附近", "prefer:65000"),
        ("花蓮縣秀林鄉立霧溪附近", "prefer:10015110"),
        ("士林區基隆河附近", "prefer:63000110"),
        ("左營區蓮池潭附近", "prefer:64000030"),
        ("魚池鄉日月潭附近", "near:10008090"),
        # The known parks of this name are in other towns.
        ("板橋區中正公園附近", "prefer:65000010"),
        ("水質在士林區基隆河附近", "prefer:63000110"),
        ("臺北市大安區大安森林公園附近", "prefer:63000030"),
        ("板橋火車站附近", "prefer:65000010"),
        ("埔里鯉魚潭附近", "near:10008020"),
        ("near Taipei in 2020, CSV", "near:63000"),
        ("near Taipei in 2020?", "near:63000"),
    ],
)
def test_words_beside_a_nearby_place_keep_its_area(text, area):
    assert resolve_area(text)[0] == area


def test_a_district_is_not_a_county_qualifying_a_landmark():
    assert resolve_area("near Zhongshan Park in Tamsui District")[0] is None


@pytest.mark.parametrize("quotes", ["「」", "《》", "“”"])
def test_a_place_in_a_quoted_title_stays_a_part_of_the_title(quotes):
    nearest, old_name = "台北最近的測站", "台中州"
    assert _nearest_as_nearby(nearest)[0] == "台北附近測站"
    assert old_name in stated_places(old_name)
    title = nearest.join(quotes)
    assert _nearest_as_nearby(title)[0] == title
    assert not stated_places(old_name.join(quotes))
