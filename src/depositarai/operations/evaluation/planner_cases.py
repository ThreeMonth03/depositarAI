"""Fixed follow-ups and their intended effects, independent of the model."""

from dataclasses import dataclass

from depositarai.api.conversation.wire.types import SearchState, ShownRecord
from depositarai.api.retrieval.schemas import FormatCondition, QueryContext
from depositarai.api.shared.dates import Interval

from .turn_roles import RecordedTurn

CLOCK = QueryContext(
    reference_time="2026-09-18T01:00:00Z", timezone="Asia/Taipei"
)
PDF = FormatCondition(include=["PDF"])
CSV = FormatCondition(include=["CSV"])
NO_PDF = FormatCondition(exclude=["PDF"])


@dataclass(frozen=True)
class Expected:
    state: SearchState
    kind: str = "refine"
    rank: int | None = None
    notices: tuple[str, ...] = ()
    # Each concept must occur once, in one of its accepted forms.
    concepts: tuple[tuple[str, ...], ...] = ()


@dataclass(frozen=True)
class Trial:
    turn: RecordedTurn
    expected: Expected


@dataclass(frozen=True)
class Group:
    name: str
    trials: tuple[Trial, Trial, Trial]


def _year(year: str):
    return Interval(start=year, end=year)


def _groups(language: str):
    chinese = language == "zh-TW"
    subject = "水鳥" if chinese else "waterbirds"
    state = SearchState(topic=subject, time=_year("2011"), formats=PDF)
    titles = (
        ("春季水鳥調查", "冬季水鳥調查")
        if chinese
        else ("Spring waterbird survey", "Winter waterbird survey")
    )
    shown = [
        ShownRecord(
            rank=i, title=title, dataset_id=f"00000000-0000-4000-8000-{i:012d}"
        )
        for i, title in enumerate(titles, 1)
    ]

    def group(
        name: str,
        zh: tuple[str, str, str],
        en: tuple[str, str, str],
        same: Expected,
        changed: Expected,
        start: SearchState = state,
    ):
        def trial(query: str, expected: Expected):
            return Trial(
                RecordedTurn(
                    query=query, state=start, context=CLOCK, shown=shown
                ),
                expected,
            )

        a, b, c = zh if chinese else en
        return Group(name, (trial(a, same), trial(b, same), trial(c, changed)))

    winter = (
        ("冬天的", "冬天", "冬季") if chinese else ("wintertime", "winter")
    )
    young = (
        ("幼鳥", "雛鳥")
        if chinese
        else ("juveniles", "juvenile", "youngbirds", "young")
    )
    for name, year, words, zh, en in (
        (
            "winter",
            "2012",
            winter,
            ("冬天的，2012 年", "只看冬天的，換成 2012 年", "換成 2012 年"),
            ("winter, 2012", "Just winter, change to 2012", "Switch to 2012"),
        ),
        (
            "young",
            "2014",
            young,
            ("只看幼鳥，2014 年", "幼鳥的，改成 2014 年", "2014 年就好"),
            ("Juveniles, 2014", "Young birds only, in 2014", "2014 only"),
        ),
    ):
        dated = state.updated({"time": _year(year)})
        yield group(
            name,
            zh,
            en,
            Expected(dated, concepts=((subject,), words)),
            Expected(dated),
        )

    for name, code, zh, en in (
        (
            "yilan",
            "10002",
            ("宜蘭優先", "先看宜蘭的", "只要宜蘭"),
            ("Yilan first", "Prefer Yilan", "Yilan only"),
        ),
        (
            "hualien",
            "10015",
            ("只看花蓮", "只要花蓮縣", "花蓮優先"),
            ("Only in Hualien", "Hualien only", "Prioritize Hualien"),
        ),
    ):
        preferred = Expected(state.with_place(f"prefer:{code}"))
        required = Expected(state.with_place(f"county:{code}"))
        if name == "yilan":
            yield group(name, zh, en, preferred, required)
        else:
            yield group(name, zh, en, required, preferred)

    yield group(
        "any-format",
        ("不限格式", "取消格式限制", "不要 PDF"),
        ("Any format is fine", "Drop the format restriction", "Exclude PDF"),
        Expected(state.updated({"formats": None})),
        Expected(state.updated({"formats": NO_PDF})),
    )
    # The earlier PDF to CSV switch is represented by the state in force.
    csv = state.updated({"formats": CSV})
    yield group(
        "return",
        ("改回 PDF", "換回 PDF", "維持 CSV"),
        ("Go back to PDF", "Switch back to PDF", "Keep CSV"),
        Expected(state),
        Expected(csv),
        csv,
    )
    butterflies = "蝴蝶" if chinese else "butterflies"
    frogs = "青蛙" if chinese else "frogs"
    yield group(
        "correction",
        ("我說的是蝴蝶，不是水鳥", "更正為蝴蝶，條件不變", "重新搜尋蝴蝶"),
        (
            "I meant butterflies, not waterbirds",
            "Correct the subject to butterflies, same filters",
            "New search for butterflies",
        ),
        Expected(state.updated({"topic": butterflies})),
        Expected(SearchState(topic=butterflies), "new_search"),
    )
    yield group(
        "restart",
        ("重新搜尋青蛙", "新搜尋，找青蛙", "改成青蛙，條件不變"),
        (
            "New search for frogs",
            "Start over with frogs",
            "Frogs, same filters",
        ),
        Expected(SearchState(topic=frogs), "new_search"),
        Expected(state.updated({"topic": frogs})),
    )
    yield group(
        "first",
        ("第一筆的來源？", "春季調查的來源？", "第一筆或第二筆的來源？"),
        (
            "Source of the first one?",
            "Source of the spring survey?",
            "Source of number 1 or number 2?",
        ),
        Expected(state, "record_question", 1),
        Expected(state, "record_question"),
    )
    yield group(
        "record",
        ("第二筆是誰做的？", "冬季調查是誰做的？", "這份調查是誰做的？"),
        (
            "Who made the second one?",
            "Who made the winter survey?",
            "Who made this survey?",
        ),
        Expected(state, "record_question", 2),
        Expected(state, "record_question"),
    )


def groups():
    return {language: tuple(_groups(language)) for language in ("zh-TW", "en")}
