"""Synthetic cases shared by the conversation test and main comparison."""

from search.tests.fixtures import PLAN, formats, include


def grammar_regressions():
    yield from _clear_regressions()
    yield from _extension_regressions()
    yield from _date_regressions()


def _clear_regressions():
    state = {
        "topic": "河口泥沙",
        "formats": formats(["CSV"], exclude=["ZIP"]),
        "extensions": formats(["csv"], exclude=["tmp"]),
    }
    for index, (query, field, edit) in enumerate(
        (
            (
                "取消格式限制，改找鹽沼植被；格式：PDF",
                "formats",
                include("JSON"),
            ),
            (
                "改找鹽沼植被；檔案格式不限，CSV 最好",
                "formats",
                include("PDF"),
            ),
            (
                "格式限制取消。改找鹽沼植被，JSON 也可以",
                "formats",
                include("XLSX"),
            ),
            (
                "副檔名不限；主題：鹽沼植被，副檔名：tsv",
                "extensions",
                include("pdf"),
            ),
            (
                "主題：鹽沼植被，副檔名＝txt；解除副檔名限制",
                "extensions",
                include("zip"),
            ),
            (
                "改找鹽沼植被！取消排除副檔名；不含 .txt",
                "extensions",
                {"include": "keep", "exclude": ["bak"]},
            ),
        ),
        1,
    ):
        yield (
            f"clear-{index}",
            {"query": query, "state": state},
            {**PLAN, "topic": "鹽沼植被", field: edit},
            None,
        )


def _extension_regressions():
    for index, (query, value) in enumerate(
        (
            ("剔除延伸檔名 bak 的沿海測站資料", "bak"),
            ("不含 suffix=tmp 的沿海測站資料", "tmp"),
            ("找沿海測站；排除擴展名：ｚｉｐ！", "zip"),
            ("查沿海測站，請剔除副檔名為 tar.gz。", "tar.gz"),
            ("沿海測站資料，副檔名：txt；這個請排除。", "txt"),
            ("沿海測站資料；副檔名＝geojson（不需要）。", "geojson"),
        ),
        1,
    ):
        edit = {"include": "keep", "exclude": [value]}
        yield (
            f"excluded-extension-{index}",
            {"query": query},
            {**PLAN, "topic": "沿海測站", "extensions": edit},
            {"extensions": formats(exclude=[value])},
        )


def _date_regressions():
    years = {"start": "2019", "end": "2024"}
    earlier = {"start": None, "end": "2022"}
    later = {"start": "2022", "end": None}
    for index, (query, expected) in enumerate(
        (
            ("2022 年或其後的高地雨量", later),
            ("高地雨量，2022 年或其前。", earlier),
            ("起點：2022 年再往後，查高地雨量", later),
            ("不限定於 2022 年的高地雨量", years),
            ("高地雨量；年份不受限於 2022 年。", years),
            ("高地雨量；2022 年另到更近的年份。", later),
        ),
        1,
    ):
        yield (
            f"qualified-date-{index}",
            {"query": query, "state": {"topic": "高地雨量", "time": years}},
            {
                **PLAN,
                "action": "refine",
                "topic": None,
                "time_op": "set",
                "time": expected,
            },
            {"time": expected},
        )
