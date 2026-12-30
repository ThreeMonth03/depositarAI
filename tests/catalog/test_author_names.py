"""Leave out the text after the first sign of a contact."""

import pytest

from depositarai.catalog.public_values import author_name

ANN, WANG = "Ann Lee", "王小明"
# The invented fields of each kind, by the name that is left.
CONTACTS = {
    "number": {
        WANG: (
            "王小明/0912-345-678",
            "王小明0912345678",
            "王小明 (02)2345-6789#123",
            "王小明（０２）２３４５－６７８９",
            "王小明 +886-2-2345-6789",
            "王小明 0912.345.678",
            "王小明 A123456789",
            "王小明 〇九一二-三四五-六七八",
        ),
        ANN: (
            "Ann Lee 02 1234 5678",
            "Ann Lee 0912\u2013345\u2013678",
            "Ann Lee 0912_345_678",
            "Ann Lee 0912, 345, 678",
            "Ann Lee 0912\u200b345\u200b678",
            "Ann Lee 555-1234",
            "Ann Lee 2019-2021 0912 345 678",
            "Ann Lee (ORCID 0000-0000-0000-0000), 0912-345-678",
            "Ann Lee (River Lab, 02 1234 5678)",
        ),
        "": ("20231105", "10-23", "1" * 120 + "李明"),
    },
    "label": {
        WANG: (
            "王小明 電話：02-1234-5678",
            "王小明 聯絡電話 1234",
            "王小明 分機 1234",
            "王小明（手機 0912345678）",
            "王小明 LINE ID: ann.lee99",
            "王小明 Tel: 2020-2021",
            "王小明 2020-2021 電話",
        ),
        ANN: (
            "Ann Lee, Tel. No.: 02-1234-5678",
            "Ann Lee, Tel/Fax: 02 2345 6789",
            "Ann Lee (O) 02-1234-5678 (H) 03-123-4567",
            "Ann Lee M: 1234",
        ),
        "": ("電話", "Tel:", "電話：〇九一二-三四五-六七八"),
    },
    "address": {
        WANG: (
            "王小明 a@例子.台灣",
            "王小明a@example.org",
            "王小明 wang @ example.org",
            "王小明 foo&#64;example.invalid",
            "王小明 email: foo at example.invalid",
            "王小明 https://example.org/ann",
        ),
        ANN: (
            "Ann Lee <ann@example.org>",
            "Ann Lee&nbsp;(e-mail: ann@example.org)",
            "Ann Lee ann(at)example(dot)org",
            "Ann Lee, ann at example dot org",
            "Ann Lee ann#example.org",
            "Ann Lee ann_at_example.org",
            "Ann Lee @annlee",
            "Ann Lee a@\u200bexample.org",
            "Ann Lee example.org/~ann",
            '<a href="mailto:ann@example.org">Ann Lee</a>',
        ),
        "": (
            "mailto:a@example.org",
            "ann [at] example.org",
            "example.org",
            "www.example.org/ann",
            "https://example.org/a; https://example.org/b",
        ),
    },
    "several authors": {
        "王小明、李四": ("王小明 0912-345-678、李四 0922-345-678",),
        "Ann Lee, Bob Ray": ("Ann Lee, 02-1234-5678, Bob Ray",),
        "Ann Lee; Bob Ray": (
            "Ann Lee; ann@example.org; Bob Ray",
            "Ann Lee\nBob Ray",
        ),
    },
}
NAMES = (
    WANG,
    "林範例、Ann Example",
    "O'Neil-Smith, Ann",
    "Y.Wu; J. K. Example",
    "Dr.Lee/Dr.Wang",
    "Example Co., Ltd.",
    "Line Example",
    "مريم",
    # A joiner belongs to the spelling in these scripts.
    "محمد\u200cرضا",
    "क्\u200dषितिज; क्\u200cषितिज",
    "3M",
    "範例大學(水利系、土木系)",
    "Expedition 2019-2021",
    "第 5 組 2024",
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (value, name)
        for kind in CONTACTS.values()
        for name, values in kind.items()
        for value in values
    ]
    + [(name, name) for name in NAMES],
)
def test_the_text_before_the_first_contact_is_left(value, expected):
    name = author_name(value)
    assert name == expected
    assert author_name(name) == name


def test_hidden_characters_are_removed_from_a_name():
    for hidden in ("\u202e", "&#8238;", "&amp;#x202e;", "\x1b", "\u200c"):
        assert author_name(f"Ann{hidden} Le{hidden}e") == ANN
        assert author_name(f"Ann Lee te{hidden}l 1234") == ANN
        assert author_name(f"Ann{hidden}\nBob{hidden}") == "Ann; Bob"


def test_a_long_credit_ends_after_a_whole_author():
    name = "範例研究者"
    assert author_name("、".join([name] * 32)) == "、".join([name] * 32)
    credit = author_name("、".join([name] * 200))
    assert credit == "、".join([name] * 85)
    # A contact after the limit of the catalog doesn't hide the first name.
    assert author_name(f"{name} 0912345678{'9' * 600}") == name
