"""Fixed questions and their intended effects, independent of the model."""

from collections.abc import Callable, Iterator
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
    count_scope: SearchState | None = None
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


Queries = tuple[str, str, str]
MakeGroup = Callable[
    [str, Queries, Queries, Expected, Expected, SearchState], Group
]


def _year(year: str):
    return Interval(start=year, end=year)


def _groups(language: str) -> Iterator[Group]:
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
        zh: Queries,
        en: Queries,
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

    yield from _subject_changes(group, chinese, state)
    yield from _count_questions(chinese, shown)


def _subject_changes(
    group: MakeGroup, chinese: bool, state: SearchState
) -> Iterator[Group]:
    local = state.with_place("county:10002")
    for name, topic, zh, en in (
        (
            "tides",
            "潮汐" if chinese else "tides",
            ("那潮汐呢？", "潮汐呢？", "潮汐"),
            ("And tides?", "What about tides?", "Tides"),
        ),
        (
            "ferries",
            "渡輪" if chinese else "ferries",
            ("那渡輪呢", "渡輪也有嗎？", "改找渡輪"),
            ("How about ferries?", "Ferries too?", "Find ferries instead"),
        ),
    ):
        yield group(
            name,
            zh,
            en,
            Expected(local.updated({"topic": topic})),
            Expected(SearchState(topic=topic), "new_search"),
            local,
        )

    for name, topic, code, zh, en in (
        (
            "orchards",
            "果園" if chinese else "orchard",
            "67000",
            (
                "臺南2021年的果園資料",
                "找2021年臺南的果園資料",
                "臺南2022年的果園資料",
            ),
            (
                "Orchard data in Tainan for 2021",
                "Find 2021 Tainan orchard datasets",
                "Orchard data in Tainan for 2022",
            ),
        ),
        (
            "bridges",
            "橋梁" if chinese else "bridge",
            "10015",
            (
                "2021年花蓮的橋梁資料",
                "有花蓮2021年的橋梁資料嗎？",
                "2022年花蓮的橋梁資料",
            ),
            (
                "2021 Hualien bridge data",
                "Any bridge datasets for Hualien in 2021?",
                "2022 Hualien bridge data",
            ),
        ),
    ):
        search = SearchState(topic=topic, place=f"prefer:{code}")
        yield group(
            name,
            zh,
            en,
            Expected(search.updated({"time": _year("2021")}), "new_search"),
            Expected(search.updated({"time": _year("2022")}), "new_search"),
            local,
        )


def _count_questions(
    chinese: bool, shown: list[ShownRecord]
) -> Iterator[Group]:
    """The count scope adds tests to the search that stays on the page."""
    empty = SearchState()

    def count(query: str, scope: SearchState, before: SearchState = empty):
        return Trial(
            RecordedTurn(
                query=query,
                state=before,
                context=CLOCK,
                shown=shown if before.has_search else [],
            ),
            Expected(before, "count", count_scope=scope),
        )

    value_notice = (
        "相關資料集可能含有你要的數據，可開啟資料集頁面查閱原始數值。",
    )

    def search(query: str, result: SearchState, notices: tuple[str, ...] = ()):
        return Trial(
            RecordedTurn(query=query, context=CLOCK),
            Expected(result, "new_search", notices=notices),
        )

    def record(query: str, topic: str, rank: int):
        state = SearchState(topic=topic)
        return Trial(
            RecordedTurn(query=query, state=state, context=CLOCK, shown=shown),
            Expected(state, "record_question", rank),
        )

    if chinese:
        yield Group(
            "counts",
            (
                count(
                    "2012 年以後有幾筆稻作資料集？",
                    SearchState(
                        topic="稻作", time=Interval(start="2012", end=None)
                    ),
                ),
                count(
                    "嘉義市有幾筆公園資料集？",
                    SearchState(topic="公園", place="prefer:10020"),
                ),
                count(
                    "有關候鳥的資料集總共有幾筆？", SearchState(topic="候鳥")
                ),
            ),
        )
        yield Group(
            "within-search",
            (
                count(
                    "其中有幾筆提供 SHP 檔？",
                    SearchState(
                        topic="海岸線",
                        formats=FormatCondition(include=["SHP"]),
                    ),
                    SearchState(topic="海岸線", time=_year("2021")),
                ),
                count(
                    "這些資料集有幾筆也有 CSV 檔？",
                    SearchState(topic="溪流生態", formats=CSV),
                    SearchState(topic="溪流生態", formats=PDF),
                ),
                count(
                    "其中有幾筆是 CSV？",
                    SearchState(topic="水質", formats=CSV),
                    SearchState(topic="水質", time=_year("2020")),
                ),
            ),
        )
        yield Group(
            "values",
            (
                search(
                    "台東山區有多少居民？",
                    SearchState(topic="山區", place="prefer:10014"),
                    value_notice,
                ),
                search(
                    "找 2019 年的車流量統計資料",
                    SearchState(topic="車流量統計", time=_year("2019")),
                ),
                search(
                    "請找屏東的降雨天數統計",
                    SearchState(topic="降雨天數統計", place="prefer:10013"),
                ),
            ),
        )
        yield Group(
            "count-or-record",
            (
                count(
                    "2020 年以後有幾筆水質的資料集提供 CSV？",
                    SearchState(
                        topic="水質的",
                        time=Interval(start="2020", end=None),
                        formats=CSV,
                    ),
                ),
                record("第二筆資料集有幾個測站？", "海水溫度", 2),
                record("第一筆資料有幾個 CSV 檔？", "稻田灌溉", 1),
            ),
        )
    else:
        yield Group(
            "counts",
            (
                count(
                    "How many datasets on coastal erosion "
                    "cover 2014 or later?",
                    SearchState(
                        topic="coastal erosion",
                        time=Interval(start="2014", end=None),
                    ),
                ),
                count(
                    "How many bird migration datasets offer GeoJSON?",
                    SearchState(
                        topic="bird migration",
                        formats=FormatCondition(include=["GEOJSON"]),
                    ),
                ),
                count(
                    "How many datasets on kelp are there in Penghu?",
                    SearchState(topic="kelp", place="prefer:10016"),
                ),
            ),
        )
        yield Group(
            "within-search",
            (
                count(
                    "How many of those come in XLSX?",
                    SearchState(
                        topic="coral reefs",
                        formats=FormatCondition(include=["XLSX"]),
                    ),
                    SearchState(topic="coral reefs", time=_year("2018")),
                ),
                count(
                    "How many of these datasets cover 2016?",
                    SearchState(topic="fox sightings", time=_year("2016")),
                    SearchState(topic="fox sightings", place="county:10002"),
                ),
                count(
                    "How many of these are CSV?",
                    SearchState(topic="water quality", formats=CSV),
                    SearchState(topic="water quality", time=_year("2020")),
                ),
            ),
        )
        yield Group(
            "values",
            (
                search(
                    "How many people live in Miaoli?",
                    SearchState(topic="people live", place="prefer:10005"),
                    value_notice,
                ),
                search(
                    "Find datasets on bicycle counts since 2010",
                    SearchState(
                        topic="bicycle counts",
                        time=Interval(start="2010", end=None),
                    ),
                ),
                search(
                    "Show me accident counts in CSV",
                    SearchState(topic="accident counts", formats=CSV),
                ),
            ),
        )
        yield Group(
            "count-or-record",
            (
                count(
                    "How many CSV datasets about water quality since 2020?",
                    SearchState(
                        topic="water quality",
                        time=Interval(start="2020", end=None),
                        formats=CSV,
                    ),
                ),
                record(
                    "How many files does the first dataset have?",
                    "crab catches",
                    1,
                ),
                record(
                    "How many trees are listed in dataset 1?",
                    "street trees",
                    1,
                ),
            ),
        )


def groups():
    return {language: tuple(_groups(language)) for language in ("zh-TW", "en")}
