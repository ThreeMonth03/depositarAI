"""Check how copied conditions leave a subject and how words stay whole."""

import pytest

from depositarai.api.conversation.turn import apply, topic_text
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mention_parts import numbered
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.types import SearchState
from tests.api.conversation.fixtures.applied import conditions, run
from tests.api.conversation.fixtures.mentions import CLOCK
from tests.support.dataset_fixtures import searched_as_text


@pytest.mark.parametrize(
    ("query", "words"),
    [
        ("八掌溪淤沙2015到2020年", ["2015到2020年"]),
        ("Bajhang silt 2015-2020", ["2015-2020"]),
        ("1999 集集地震", ["1999"]),
        ("CSV parser", ["CSV"]),
        ("英文資料的 PDF 閱讀器", ["英文資料", "PDF"]),
        ("不限時間", ["不限時間"]),
    ],
)
def test_words_that_only_name_the_subject_are_no_silent_filter(query, words):
    applied = run(query, ["topic"] * len(words), query, "new_search")
    assert applied.state == SearchState(topic=query)
    assert applied.notices == (searched_as_text(*words),)


@pytest.mark.parametrize(
    ("role", "place"),
    [
        ("topic", "topic"),
        ("unsure", "topic"),
        ("include", "notice"),
        ("only", "notice"),
    ],
)
def test_a_format_that_names_the_subject_filters_nothing(role, place):
    topic = "ODS 轉檔工具"
    applied = run(f"{topic}，要 ODS", [role, "include"], topic, "new_search")
    assert conditions(applied.state) == {"formats": "ODS"}
    assert applied.state.topic == topic
    assert applied.placed == {"1": place, "2": "state"}
    # A role that contradicts the topic is not lost silently.
    assert bool(applied.notices) == (place == "notice")


def test_a_format_filters_also_if_a_name_behind_it_has_the_same_word():
    topic = "PDF readers"
    applied = run(f"Also PDF, {topic}", ["include", "topic"], topic)
    assert conditions(applied.state) == {"formats": "PDF"}
    assert applied.state.topic == topic


def test_a_copied_waiver_does_not_turn_a_format_into_a_name():
    query = "朱鷺 CSV 不限時間"
    applied = run(query, ["include", "remove"], query, "new_search")
    assert conditions(applied.state) == {"formats": "CSV"}
    assert applied.state.topic == "朱鷺"
    assert applied.placed == {"1": "state", "2": "state"}


def test_repeated_condition_can_have_two_roles():
    applied = run(
        "我2016年開始賞鳥，找2016年的朱鷺",
        ["unsure", "include"],
        "朱鷺",
        "new_search",
    )
    assert conditions(applied.state) == {"time": "2016/2016"}
    assert applied.placed == {"1": "notice", "2": "state"}


def test_topic_role_without_the_phrase_in_the_topic_is_disclosed():
    applied = run(
        "我 2016 年開始賞鳥，想看朱鷺", ["topic"], "朱鷺", "new_search"
    )
    assert conditions(applied.state) == {}
    assert applied.notices == ("未套用的條件：2016 年。",)


@pytest.mark.parametrize(
    ("message", "topic", "expected"),
    [
        ("tides, CC BY-NC or CC BY", "tides CC BY-NC", "tides"),
        ("tides, CC BY or CC BY-NC", "tides CC BY-NC", "tides"),
        # The word behind a licence can make it a part of the subject.
        ("CC BY-NC 和 CC BY 的潮位", "CC BY-NC 潮位", "CC BY-NC 潮位"),
    ],
)
def test_a_condition_is_not_cut_out_of_a_longer_one(message, topic, expected):
    applied = run(message, ["include", "include"], topic, "new_search")
    assert applied.state.topic == expected


def test_mentions_beyond_the_numbered_ones_are_disclosed():
    years = [f"{year}年" for year in range(1990, 2004)]
    mentions = read_mentions("、".join(years), CLOCK)
    roles = {str(n): "topic" for n in range(1, 13)}
    applied = apply_roles(
        SearchState(), mentions, roles, " ".join(years[:12]), "new_search"
    )
    assert applied.notices == (
        searched_as_text(*years[:12]),
        "未套用的條件：2002年、2003年。",
    )


def test_a_repeated_condition_is_looked_up_once_for_each_copy(monkeypatch):
    lookups = []
    copied = topic_text.copied_in

    def counted(*args, **options):
        lookups.append(args)
        return copied(*args, **options)

    monkeypatch.setattr(topic_text, "copied_in", counted)
    mentions = read_mentions("今天" * 60 + "的水位", CLOCK)
    roles = dict.fromkeys(numbered(mentions), "include")
    topic = "今天" * 20 + "水位"
    applied = apply_roles(SearchState(), mentions, roles, topic, "new_search")
    assert applied.state.topic == "水位"
    # At the end, each of the two readings finds no more copies.
    assert len({(item.cue, item.text) for item in mentions}) == 2
    assert len(lookups) == 22


def test_a_condition_in_the_message_is_found_at_its_own_place(monkeypatch):
    found = []
    copied = topic_text.copied_in

    def listed(*args, **options):
        copies = [*copied(*args, **options)]
        found.append([copy.start() for copy in copies])
        return iter(copies)

    monkeypatch.setattr(topic_text, "copied_in", listed)
    message = "水位" + " .csv" * 40
    mentions = read_mentions(message)
    roles = dict.fromkeys(numbered(mentions), "include")
    applied = apply_roles(
        SearchState(), mentions, roles, message, "new_search"
    )
    assert applied.state.topic == "水位"
    # Without its place, a condition would look at all 40 copies.
    assert found == [[item.span[0]] for item in reversed(mentions)]
    assert len(found) == 40


def test_only_the_last_copy_of_a_place_is_read_before_it_leaves(monkeypatch):
    read = []
    without_distance = topic_text.cues.without_distance

    def counted(text):
        read.append(text)
        return without_distance(text)

    monkeypatch.setattr(topic_text.cues, "without_distance", counted)
    copies = 40
    message = "臺南" * copies + " 水質"
    mentions = read_mentions(message)
    roles = dict.fromkeys(numbered(mentions), "include")
    # The planner's topic isn't the message, so its places have no offsets.
    applied = apply_roles(
        SearchState(), mentions, roles, message + "資料", "new_search"
    )
    assert applied.state.topic == "水質資料"
    # Each copy needs only the words before it and behind it.
    assert len(read) == 2 * copies


def test_a_repeated_file_name_is_looked_up_once_in_the_topic(monkeypatch):
    lookups = []
    copied = apply.copied_in

    def counted(*args, **options):
        lookups.append(options)
        return copied(*args, **options)

    monkeypatch.setattr(apply, "copied_in", counted)
    mentions = read_mentions("PDF readers、" * 30)
    roles = dict.fromkeys(numbered(mentions), "topic")
    topic = "PDF readers"
    applied = apply_roles(SearchState(), mentions, roles, topic, "new_search")
    assert applied.state.topic == topic
    assert lookups.count({"inside": True}) == 1 < len(mentions)


@pytest.mark.parametrize(
    ("query", "topic"),
    [
        ("和牛的產量", "和牛的產量"),
        ("及格率", "及格率"),
        ("與會人數，CSV", "與會人數"),
        ("2019 年的和平島公園", "和平島公園"),
        ("臺南市的及時雨量", "及時雨量"),
        ("CSV，與鯨共游紀錄", "與鯨共游紀錄"),
        ("埃及", "埃及"),
        ("2019 年公民參與", "公民參與"),
        ("總和，PDF", "總和"),
        ("海龜，2019 年和 2021 年", "海龜"),
        ("2019 年、2020 年及 2021 年的海龜", "海龜"),
    ],
)
def test_a_connecting_character_can_belong_to_a_word(query, topic):
    mentions = read_mentions(query)
    roles = dict.fromkeys(numbered(mentions), "include")
    result = apply_roles(SearchState(), mentions, roles, query, "new_search")
    assert result.state.topic == topic


@pytest.mark.parametrize(
    ("topic", "left"),
    [
        ("大安區的及格率", "及格率"),
        ("和平島公園 大安區", "和平島公園"),
        ("大安區和服展", "和服展"),
        ("大安區 和 海龜", "海龜"),
        ("埃及文物，埃及 大安區", "埃及文物，埃及"),
    ],
)
def test_a_word_stays_whole_beside_a_chosen_place(topic, left):
    """The text can't tell 和海龜 from 和服, so only a lone 和 goes."""
    assert topic_text.without_place_name(topic, "大安區") == left


def test_the_words_between_two_filters_can_be_the_subject():
    query = "-PDF birds 2020"
    applied = run(query, ["exclude", "include"], query, "new_search")
    assert applied.state.topic == "birds"


@pytest.mark.parametrize(
    ("topic", "found"), [("測站A 水質", True), ("測站A2 水質", False)]
)
def test_a_name_is_not_found_in_a_longer_one(topic, found):
    assert topic_text.named_in("測站A", topic) == found


def test_a_place_repeated_behind_a_distance_leaves_the_topic():
    """The first copy takes the distance with it, so the next one moves."""
    topic = "here within 5 km of Hsinchu Hsinchu"
    assert topic_text.without_place_name(topic, "Hsinchu") == "here"
