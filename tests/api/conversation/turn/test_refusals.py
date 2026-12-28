"""Never take the refusal of a condition for a request for it.

A refusal that surely means the value leaves the planner no other role. In
every other case the wording and the planner must agree.
"""

from itertools import product
from unittest.mock import patch

import pytest

from depositarai.api.conversation.turn import file_mentions
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.turn.roles import (
    allowed_roles,
    plain_roles,
)
from depositarai.api.conversation.wire.types import SearchState

CLOCK = {
    "reference_time": "2025-06-18T09:00:00+08:00",
    "timezone": "Asia/Taipei",
}
FIRST = SearchState()
FOLLOW_UP = SearchState.model_validate(
    {"topic": "沙丘", "formats": {"mode": "any", "include": ["KML"]}}
)
# The refusal stands before the value, after it, or on both sides of it.
REFUSALS = (
    "不要給我{}",
    "請不要給我{}",
    "別再給我{}了",
    "麻煩別給我{}",
    "不想要{}",
    "我不想看到{}",
    "我討厭{}",
    "拒絕{}",
    "跳過{}",
    "{}我不要",
    "{}的不要",
    "{}別給我",
    "{}就免了",
    "{}請略過",
    "{}不用給我",
    "{}不行",
    "don't give me {}",
    "please don't show me any {}",
    "I don't want {}",
    "{} I don't want",
    "{} are not wanted",
    "I have no use for {}",
)
# One word rejects every value before it.
SHARED = (
    "{}都不要",
    "{}通通不要",
    "{}一概不要",
    "{}全部排除",
    "{}都別給我",
    "{}我都不需要",
)
VALUES = (
    "PDF",
    ".zip",
    "副檔名 zip",
    "任何 PDF",
    "CSV、PDF",
    "CSV 跟 PDF",
    "PDF 以及 CSV",
    ".zip、.rar",
    "2019 年",
    "2015 到 2018 年",
    "2018、2020 年",
    "2018、2019、2020 年",
    "2018 or 2019 or 2020",
    "2015 年以前",
    "去年",
    "台北",
)


def offered(query, state=FIRST):
    return [
        {*allowed_roles(mention, state)}
        for mention in read_mentions(query, CLOCK)
    ]


@pytest.mark.parametrize(
    "query",
    ["not downloadable", "不能下載", "不要可以下載的", "not CC BY"],
)
def test_a_negated_choice_cannot_be_requested(query):
    (mention,) = read_mentions(query, CLOCK)
    held = SearchState.model_validate(
        {"topic": "water", "file_access": {"include": ["none"]}}
    )
    for state, role in ((FIRST, "include"), (FIRST, "only"), (held, "also")):
        assert role not in allowed_roles(mention, state)
        result = apply_roles(
            state, (mention,), {"1": role}, "water", "new_search"
        )
        assert getattr(result.state, mention.field) is None
        assert mention.text in "".join(result.notices)


@pytest.mark.parametrize("state", [FIRST, FOLLOW_UP], ids=["first", "next"])
@pytest.mark.parametrize("subject", ["", "找河川水位，"])
@pytest.mark.parametrize("value", VALUES)
def test_a_refused_value_can_only_be_excluded(value, subject, state):
    for wording in REFUSALS + SHARED:
        query = subject + wording.format(value)
        roles = offered(query, state)
        assert roles, query
        for role in roles:
            assert role <= {"unsure", "exclude"}, query


@pytest.mark.parametrize(
    ("query", "wanted"),
    [
        # The refusal belongs to another value or clause.
        ("不要給我 PDF，我要 CSV", [False, True]),
        ("PDF 我不要，CSV 就好", [False, True]),
        ("CSV 給我，PDF 別給我", [True, False]),
        ("CSV 我不要，也不要 PDF", [False, False]),
        ("要 CSV 不要給我 PDF", [True, False]),
        ("I want neither PDF nor CSV", [False, False]),
        ("剔除副檔名為 zip 的", [False]),
        ("不要 PDF，還有要 CSV", [False, True]),
        ("我要的不是 CSV 是 PDF", [False, True]),
        ("CSV 就好，台北的不要", [True, False]),
        ("只要 CSV，2019 年的我不要", [True, False]),
        ("不要給我台北的，PDF 可以", [False, True]),
        ("2019 年的別給我，要 .zip", [False, True]),
        ("don't give me PDF, CSV is fine", [False, True]),
        ("CSV please, but I don't want Taipei", [True, False]),
        ("不要台北但是台南", [False, True]),
        ("台北的不要但台南也可以", [False, True]),
        # Only the planner can tell whether 台北 is refused with the schools.
        ("不要 CSV。不要學校的台北水質", [False, False]),
        # It rejects everything else.
        ("只要 CSV 其他不要", [True]),
        ("CSV 就好，別的不要", [True]),
        # It rejects nothing.
        ("有沒有 PDF", [True]),
        ("能不能給我 PDF", [True]),
        ("為什麼不給我 PDF", [True]),
        ("別忘了 PDF", [True]),
        ("PDF 不用改", [True]),
        ("不是只要 PDF", [True]),
        ("不要只看 2019 年", [True]),
        ("台北不變", [True]),
        ("不行的話給我 PDF", [True]),
        ("分別給我 PDF 和 CSV", [True, True]),
        ("特別想要 PDF", [True]),
        ("性別統計 CSV", [True]),
        ("別墅分布 CSV", [True]),
        ("why don't you give me PDF", [True]),
        ("not just PDF", [True]),
        ("別把 PDF 改成 CSV", [True, True]),
        ("don't change to PDF", [False]),
    ],
)
def test_a_refusal_of_something_else_leaves_the_value(query, wanted):
    roles = offered(query)
    assert [bool({"include", "only"} & role) for role in roles] == wanted


def outcome(query, text, role, state=FIRST, kind="new_search"):
    """Give one condition a role and return the formats and the notices."""
    mentions = read_mentions(query, CLOCK)
    (number,) = [
        str(index)
        for index, item in enumerate(mentions, 1)
        if item.text == text
    ]
    applied = apply_roles(state, mentions, {number: role}, "潮位", kind)
    formats = applied.state.formats
    return (
        formats.include if formats else [],
        formats.exclude if formats else [],
        "".join(applied.notices),
    )


@pytest.mark.parametrize(
    "query",
    [
        "不要匯出 PDF",
        "PDF 水質報告不要",
        "別拿 PDF 給我",
        "別放 PDF",
        "不要出現 PDF",
        "PDF 的話就不必了",
        "不要太舊的 PDF",
        "I don't want scanned PDF",
    ],
)
@pytest.mark.parametrize("state", [FIRST, FOLLOW_UP], ids=["first", "next"])
def test_an_uncertain_refusal_needs_the_planner_to_agree(query, state):
    include, exclude, notices = outcome(query, "PDF", "exclude", state)
    assert (include, exclude) == ([], ["PDF"])
    assert "PDF" not in notices
    for role in ("unsure", "include", "also", "only"):
        include, exclude, notices = outcome(query, "PDF", role, state)
        assert (include, exclude) == ([], []), role
        assert "PDF" in notices, role


IN_FORCE = SearchState.model_validate(
    {
        "topic": "沙丘",
        "time": {"start": "2019", "end": "2019"},
        "formats": {"include": ["PDF"]},
        "extensions": {"include": ["zip"]},
        "place": f"county:{63000}",
    }
)


@pytest.mark.parametrize(
    "query",
    [
        "除了 PDF 其他都不要",
        "PDF 以外的都不要",
        "除 PDF 外都別給我",
        "不要給我 PDF 以外的檔案",
        "I don't want anything except PDF",
        "skip everything except PDF",
        "nothing but PDF",
        "no formats but PDF",
        "no file types but PDF",
        "其他的不要，PDF 除外",
        "不是 PDF 的都不要",
        "不是 PDF 的我一概不看",
        "非 PDF 不要",
        "沒有 PDF 的就不用了",
        "把不是 PDF 的刪掉",
        "如果不是 PDF，就不要",
        "nothing that isn't in PDF: tide levels",
        "drop everything that's not a PDF",
        "don't give me non-PDF files",
        "all but PDF can be left out",
        "skip it unless it's PDF",
    ],
)
@pytest.mark.parametrize("state", [FIRST, FOLLOW_UP], ids=["first", "next"])
def test_two_negations_never_reject_the_value(query, state):
    """不是 PDF 的都不要 asks for PDF, so an answer "exclude" is no use."""
    (roles,) = offered(query, state)
    for role in roles & {"include", "only"}:
        assert outcome(query, "PDF", role, state) == (["PDF"], [], "")
    for role in roles & {"exclude", "remove", "unsure"}:
        include, exclude, notices = outcome(query, "PDF", role, state)
        assert (include, exclude) == ([], []), role
        assert "PDF" in notices, role
        assert "排除 PDF" not in notices, role


def in_force(state):
    """Say which conditions of IN_FORCE the search still has."""
    return {
        "PDF": bool(state.formats) and "PDF" in state.formats.include,
        ".zip": bool(state.extensions) and "zip" in state.extensions.include,
        "2019 年": state.time == IN_FORCE.time,
        "台北": state.place == IN_FORCE.place,
    }


@pytest.mark.parametrize(
    "wording",
    [
        "不是{}的都不要",
        "除了{}其他都不要",
        "nothing except {}",
        "no need to drop {}",
    ],
)
@pytest.mark.parametrize("value", ["PDF", ".zip", "2019 年", "台北"])
def test_two_negations_keep_the_value_in_force(wording, value):
    query = wording.format(value)
    mentions = read_mentions(query, CLOCK)
    for role in offered(query, IN_FORCE)[0] - {"near"}:
        applied = apply_roles(IN_FORCE, mentions, {"1": role}, None, "refine")
        assert in_force(applied.state)[value], role
        if role in {"exclude", "remove", "unsure"}:
            assert value in "".join(applied.notices), role


@pytest.mark.parametrize(
    "query",
    ["不要排除 PDF", "取消 PDF 排除", "PDF 不要排除", "don't exclude PDF"],
)
def test_a_refused_exclusion_is_one_refusal(query):
    state = SearchState.model_validate({"formats": {"exclude": ["PDF"]}})
    assert offered(query, state) == [{"unsure", "remove"}]
    assert outcome(query, "PDF", "remove", state, "refine") == ([], [], "")


@pytest.mark.parametrize(
    "words",
    [
        "{} is not required",
        "{} isn’t necessary",
        "{} files are unnecessary",
        "{} files are not required, CSV is not necessary",
    ],
)
def test_a_format_that_is_not_necessary_is_no_unwanted_file(words):
    state = SearchState.model_validate({"formats": {"include": ["PDF"]}})
    assert offered(words.format("PDF"), state)[0] == {"unsure", "remove"}
    # A period has always been excluded this way.
    period, *_ = read_mentions(words.format("2020"), CLOCK)
    assert (period.text, period.cue) == ("2020", "exclude")


# A is wanted and B is refused.
PAIRS = (
    "{A}，不要{B}",
    "不要{B}，{A}就好",
    "要{A}，{B}不要",
    "{A}可以，{B}不行",
    "給我{A}，但不要{B}的",
    "{B}的不看，{A}可以",
    "{A}，{B}除外",
    "{A} without {B}",
    "{A}, but I don't want {B}",
    "don't give me {B}, {A} is fine",
    "{A} please, {B} not needed",
)


@pytest.mark.parametrize("wanted", ["PDF", ".zip", "2019 年", "台北"])
@pytest.mark.parametrize("refused", ["CSV", ".rar", "2015 年", "高雄"])
@pytest.mark.parametrize("pair", PAIRS)
def test_a_refusal_belongs_to_one_of_two_conditions(pair, wanted, refused):
    query = "找河川水位，" + pair.format(A=wanted, B=refused)
    roles = {
        mention.text: {*allowed_roles(mention, FIRST)}
        for mention in read_mentions(query, CLOCK)
    }
    (given,) = [roles[text] for text in roles if wanted in text]
    (left_out,) = [roles[text] for text in roles if refused in text]
    assert "include" in given
    assert left_out <= {"unsure", "exclude"}


@pytest.mark.parametrize("value", [*VALUES, "英文資料", "英文的資料"])
def test_without_the_planner_a_refused_value_is_no_wish(value):
    beside = ("{A}，{B}都不要", "{B}和{A}都不要", "no {A} from {B}")
    pairs = [
        pair.replace("{A}", value).replace("{B}", other)
        for pair, other in product(beside, ["PDF", "2019 年", "高雄"])
    ]
    more = ("不限於{}", "不只{}", "not just {}", "除了{}以外")
    alone = [wording.format(value) for wording in REFUSALS + SHARED + more]
    for query in (*alone, *pairs):
        mentions = read_mentions(query, CLOCK)
        roles = plain_roles(query, mentions, FIRST).values()
        assert mentions, query
        assert {*roles} <= {"unsure", "exclude"}, query


@pytest.mark.parametrize("query", ["2020 nicht als PDF", "2020年 PDFで"])
def test_unread_words_withhold_only_the_format(query: str):
    with patch.object(file_mentions, "_THIRD_LANGUAGE", True):
        items = read_mentions(query)
    roles = plain_roles(query, items, FIRST)
    assert roles == {"1": "include", "2": "unsure"}
    applied = apply_roles(FIRST, items, roles, "water", "new_search")
    assert applied.state.formats is None
    assert applied.state.time.start == "2020"
    assert any("未套用的條件：PDF" in notice for notice in applied.notices)


@pytest.mark.parametrize(
    ("query", "cues"),
    [
        # Unread words between two values can belong to the first one.
        ("水質 PDFまたはCSV以外", ["unclear_refusal", "exclude"]),
        ("water except PDF and CSV", ["exclude", "exclude"]),
        ("水質不要PDF和CSV", ["exclude", "exclude"]),
        ("Wasser ohne PDF, CSV", ["unclear_refusal", "unclear_refusal"]),
        ("Wasser ohne PDF，CSV", ["unclear_refusal", "unclear_refusal"]),
        ("Wasser, PDF, CSV, XLSX", ["", "", ""]),
        ("Wasser ohne PDF, CSV, XLSX", ["unclear_refusal"] * 3),
        ("Wasser PDF,CSV。XLSX", ["unclear_refusal", "unclear_refusal", ""]),
        ("Wasser, PDF, CSV", ["", ""]),
        (
            "水質 PDF、CSV、XLSX以外",
            ["unclear_refusal", "unclear_refusal", "exclude"],
        ),
        ("PDF、CSV、XLSX以外", ["exclude"] * 3),
        ("PDF, CSV, XLSX nicht", ["unclear_refusal"] * 3),
    ],
)
def test_only_what_we_read_settles_the_formats_of_a_list(query, cues):
    with patch.object(file_mentions, "_THIRD_LANGUAGE", True):
        items = read_mentions(query)
    assert [item.cue for item in items] == cues


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Wasser -PDF", ("unsure", "exclude")),
        ("Wasser format:PDF", ("unsure", "include")),
        ("Wasser not PDF", ("unsure", "exclude")),
        ("水質不要PDF", ("unsure", "exclude")),
        ("Wasser, PDF", ("unsure", "include", "only", "topic")),
        ("Wasser nicht als .pdf", ("unsure", "include", "only", "topic")),
    ],
)
def test_explicit_roles_and_other_fields_stay_fixed(
    query: str, expected: tuple[str, ...]
):
    with patch.object(file_mentions, "_THIRD_LANGUAGE", True):
        [item] = read_mentions(query)
    assert allowed_roles(item, FIRST) == expected


def test_without_the_planner_a_plain_wish_is_applied():
    for query in ("那 2019 年呢？", "PDF 就好", "台北的，謝謝"):
        mentions = read_mentions(query, CLOCK)
        assert plain_roles(query, mentions, FIRST) == {"1": "include"}


@pytest.mark.parametrize(
    ("query", "text"),
    [("不要 2019 年的 PDF", "PDF"), ("不要台北的 PDF", "PDF")],
)
def test_the_refusal_of_a_period_or_place_says_nothing_of_a_format(
    query, text
):
    assert outcome(query, text, "include")[:2] == (["PDF"], [])
    assert outcome(query, text, "exclude")[:2] == ([], [])


@pytest.mark.parametrize(
    "wording",
    [
        "不要拿掉{A}，加上{B}",
        "{A}別拿掉，也要{B}",
        "不要把{A}拿掉，加{B}",
        "別刪掉{A}，我還要{B}",
        "{B}也要，但不要取消{A}",
        "{A}不變，加{B}",
        "保留{A}，再加{B}",
        "don't remove {A}, add {B}",
        "{A} should not be removed, but also {B}",
        "add {B} without dropping {A}",
        "keep {A} and add {B}",
        "don't drop {A} — just add {B}",
        "don't give up on {A} – include {B} too",
        "{A}不能少，再加{B}",
        "{A}不要丟，{B}也加",
        "別把{A}換掉，加{B}",
    ],
)
@pytest.mark.parametrize("kept", ["PDF", ".zip", "2019 年", "台北"])
@pytest.mark.parametrize("added", ["CSV", ".rar", "2015 年", "高雄"])
def test_a_refused_removal_keeps_the_condition(wording, kept, added):
    """No answer of the planner ends a condition that the message keeps."""
    query = wording.format(A=kept, B=added)
    mentions = read_mentions(query, CLOCK)
    offered = [allowed_roles(mention, IN_FORCE) for mention in mentions]
    for roles in product(*offered):
        numbers = {str(n): role for n, role in enumerate(roles, 1)}
        after = apply_roles(IN_FORCE, mentions, numbers, None, "refine").state
        assert in_force(after)[kept], roles
