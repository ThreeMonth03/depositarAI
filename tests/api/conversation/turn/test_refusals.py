"""Never take the refusal of a condition for a request for it."""

import pytest

from search.api.conversation.turn.apply import apply_roles
from search.api.conversation.turn.mentions import read_mentions
from search.api.conversation.turn.roles import ROLES, allowed_roles
from search.api.conversation.wire_types import SearchState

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
    "別拿{}給我",
    "別放{}",
    "不想要{}",
    "我不想看到{}",
    "不要出現{}",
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
    "{}的話就不必了",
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
    "CSV、PDF",
    "CSV 跟 PDF",
    ".zip、.rar",
    "2019 年",
    "2015 到 2018 年",
    "2018、2020 年",
    "2015 年以前",
    "去年",
    "台北",
)


def offered(query, state=FIRST):
    return [
        {*allowed_roles(mention, state)}
        for mention in read_mentions(query, CLOCK)
    ]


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
        ("我要的不是 CSV 是 PDF", [False, True]),
        ("CSV 就好，台北的不要", [True, False]),
        ("只要 CSV，2019 年的我不要", [True, False]),
        ("不要給我台北的，PDF 可以", [False, True]),
        ("2019 年的別給我，要 .zip", [False, True]),
        ("don't give me PDF, CSV is fine", [False, True]),
        ("CSV please, but I don't want Taipei", [True, False]),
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
    ],
)
def test_a_refusal_of_something_else_leaves_the_value(query, wanted):
    roles = offered(query)
    assert [bool({"include", "only"} & role) for role in roles] == wanted


@pytest.mark.parametrize(
    ("query", "text"),
    [
        ("不要 2019 年的 PDF", "PDF"),
        ("不要台北的 CSV", "CSV"),
        ("PDF 水質報告不要", "PDF"),
        ("不要匯出 PDF", "PDF"),
        ("沒有 PDF 的資料", "PDF"),
        ("CSV 台北不要", "CSV"),
        ("要 CSV，PDF 都不要", "CSV"),
    ],
)
@pytest.mark.parametrize("state", [FIRST, FOLLOW_UP], ids=["first", "next"])
def test_an_unclear_refusal_applies_nothing_and_says_so(query, text, state):
    mentions = read_mentions(query, CLOCK)
    (index,) = [
        index for index, item in enumerate(mentions) if item.text == text
    ]
    assert allowed_roles(mentions[index], state) == ("unsure",)
    for role in ROLES[mentions[index].field]:
        applied = apply_roles(
            state, mentions, {str(index + 1): role}, "潮位", "new_search"
        )
        assert applied.state.formats is None
        assert text in "".join(applied.notices)
