"""Synthetic cases shared by the conversation test and main comparison."""

from tests.support.dataset_fixtures import PLAN, formats, include


def grammar_regressions():
    yield from _clear_regressions()
    yield from _extension_regressions()
    yield from _date_regressions()


def written_format_regressions():
    state = {
        "topic": "沙洲高程",
        "formats": formats(["CSV"], exclude=["ZIP"]),
    }
    cases = (
        ("取消格式限制；改查泥灘水鳥；格式：PDF", ["PDF"], "any"),
        ("不限格式。改查泥灘水鳥，PDF 檔", ["PDF"], "any"),
        ("清除格式條件, 只要 PDF; 改查泥灘水鳥", ["PDF"], "any"),
        ("只要 PDF；查泥灘水鳥；原本的格式限制取消", ["PDF"], "any"),
        ("取消格式限制; 改查泥灘水鳥. 包含 PDF", ["PDF"], "any"),
        ("改查泥灘水鳥; 格式: PDF；格式不限", ["PDF"], "any"),
        ("PDF 檔。改查泥灘水鳥; 取消格式限制", ["PDF"], "any"),
        (
            "取消格式限制；查泥灘水鳥，格式：PDF 或 XLSX",
            ["PDF", "XLSX"],
            "any",
        ),
    )
    for query, values, mode in cases:
        yield (
            {"query": query, "state": state},
            {
                **PLAN,
                "topic": "泥灘水鳥",
                "formats": include(*values, mode=mode),
            },
            {"formats": formats(values, mode=mode)},
        )


def cross_clause_period_regressions():
    retained = {"start": "2019", "end": "2023"}
    earlier = {"start": None, "end": "2021"}
    later = {"start": "2021", "end": None}
    cases = (
        ("2021 年，並非只要這一年", None),
        ("2021 年；只是其中一年", None),
        ("2021 年. 並非僅限這一年", None),
        ("非僅限這一年。也查 2021 年", None),
        ("縮到 2021 年，亦可更早", earlier),
        ("縮到 2021 年; 也可以更晚", later),
        ("還要其他年份。縮到 2021 年", retained),
        ("更早的年份也算, 縮到 2021 年", earlier),
    )
    for query, expected in cases:
        yield (
            {"query": query, "state": {"topic": "車站客流", "time": retained}},
            {
                **PLAN,
                "action": "refine",
                "topic": None,
                "time_op": "set" if expected else "keep",
                "time": expected,
            },
            {"time": expected} if expected else None,
        )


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
