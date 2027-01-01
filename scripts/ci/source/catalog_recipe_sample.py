"""Sanitized representatives of the frozen catalog used for the recipe gate."""

import json

from depositarai.catalog.resources import canonical_dataset_url, resource_url

_CSV = ("CSV", "csv", "text/csv")
_PDF = ("PDF", "pdf", "application/pdf")


def _id(number):
    return f"00000000-0000-4000-8000-{number:012d}"


def _dataset(number, *formats, **metadata):
    slug = f"recipe-sample-{number}"
    return {
        "id": _id(number),
        "name": slug,
        "title": "Station measurements",
        "notes": "The observations were made near the stations in this file.",
        "organization": {"name": "sample-lab", "title": "Example laboratory"},
        "tags": [{"name": "dataset"}, {"name": "observations"}],
        "state": "active",
        "type": "dataset",
        "private": False,
        "metadata_modified": "2025-01-01T00:00:00",
        "resources": [
            {
                "id": _id(number * 100 + offset),
                "name": f"observations-2018.{extension}",
                "format": declared,
                "mimetype": media_type,
                "url": f"https://depositarai.test/files/data.{extension}",
                "description": "Hourly observations",
            }
            for offset, (declared, extension, media_type) in enumerate(formats)
        ],
        **metadata,
    }


def _profile(row, kind, text):
    dataset_url = canonical_dataset_url(row["name"])
    resource_id = row["resources"][0]["id"]
    return {
        "context": {
            "resource_id": resource_id,
            "name": "Observations",
            "format": kind,
            "url": resource_url(dataset_url, resource_id),
            "columns": text.split() if kind == "CSV" else [],
            "excerpt": text[:320] if kind == "PDF" else "",
        },
        "index_text": text,
        "profile_sha256": "a" * 64,
        "source_manifest_sha256": "b" * 64,
        "content_sha256": "c" * 64,
        "extractor_image_id": "sha256:" + "d" * 64,
        "extractor_source_sha256": "e" * 64,
        "acquired_at": 1_800_000_000,
        "truncated": False,
    }


def _aggregate_text(number, tail):
    row = _dataset(number, *([_CSV] * 32))
    description = ("a" * 254 + "@ ") * 63
    for resource in row["resources"][:-1]:
        resource["description"] = description
    row["resources"][-1]["description"] = tail
    return row


def _geometry_samples():
    shell = [[0, 0], [17, 0], [17, 17], [0, 17], [0, 0]]
    holes = [
        [[x, y], [x + 0.5, y], [x, y + 0.5], [x, y]]
        for x in range(1, 17)
        for y in range(1, 17)
    ]
    line = {"type": "LineString", "coordinates": [[0, 0], [1, 1]] * 32768}
    # Rollback must also accept publisher strings and ordinate counts that
    # rely on the previous release's full record and position budgets.
    encoded = json.dumps(line, separators=(",", ":")).ljust(512_001)
    return [
        _dataset(9, spatial=encoded),
        _dataset(
            10, spatial={"type": "Polygon", "coordinates": [shell, *holes]}
        ),
        _dataset(
            11, spatial={"type": "MultiPoint", "coordinates": [[0, 0]] * 2048}
        ),
        _dataset(
            12, spatial={"type": "MultiPoint", "coordinates": [[0, 0]] * 2049}
        ),
    ]


def _located_samples():
    """Return datasets whose location is only in the text of a file."""
    texts = {
        13: ("Bridge repair", "座標 TWD97 X:305000 Y:2770000"),
        14: ("Harbour survey", "位置 (22.59855, 120.29971)"),
        15: ("Stream works", "起點 24°26'42.7\"N 118°18'52.3\"E"),
        # The place in the file isn't in the county of the title.
        16: ("花蓮縣河川工程", "座標 TWD97 X:305000 Y:2770000"),
        # The title and the file name two towns of one county.
        21: ("高雄市左營區護岸工程", "座標 TWD97 X:178000 Y:2500000"),
    }
    rows = {
        number: _dataset(number, _PDF, title=title, notes="")
        for number, (title, _) in texts.items()
    }
    return list(rows.values()), {
        row["id"]: [_profile(row, "PDF", texts[number][1])]
        for number, row in rows.items()
    }


def sample(*, version: int):
    """Return the records and the texts of their files."""
    csv = _dataset(
        1,
        _CSV,
        ("XLS", "csv", "text/csv"),
        title="河川測站逐月水位",
        author="Example laboratory",
        maintainer="Station manager",
        remarks="Daily readings",
        process_step="Calibrated before use",
        keywords=["rainfall"],
        groups=["Rivers", "濕地 / Wetlands"],
        language=["zho"],
        data_type=["table"],
        license_id="cc-by",
        license_title="Creative Commons Attribution",
        metadata_created="2024-01-01",
        notes=(
            "<b>觀測日期及流量</b> contact@depositarai.test "
            "<script>Supplemental archive</script>"
        ),
        start_time="2020-01-01",
        end_time="2020-12-31",
        spatial={"type": "Point", "coordinates": [121.52, 25.04]},
    )
    # These years lie outside the stated period.
    csv["resources"][0]["name"] = "111年5月水位_112年1月更新"
    pdf = _dataset(
        2,
        _PDF,
        ("", "zip", "application/zip"),
        title="108~109年逐月報告",
        notes="所附檔案含每月測站觀測結果。" * 80,
        spatial={"type": "Polygon", "coordinates": []},
        x_min=121.48,
        y_min=25.01,
        x_max=121.53,
        y_max=25.06,
    )
    county = _dataset(
        3,
        ("", "csv", "text/csv"),
        title="花蓮縣河川流量監測資料 2020–2022",
        tags=[{"name": "花蓮縣"}, {"name": "www.depositarai.test/stations"}],
        notes="",
    )
    partial = _dataset(4, _CSV, start_time="2021-03", end_time=None)
    unknown = _dataset(5, title="", notes="", tags=[], metadata_modified=None)
    polygon = _dataset(
        6,
        _CSV,
        spatial={
            "type": "MultiPolygon",
            "coordinates": [
                [
                    [
                        [121.45, 25.01],
                        [121.46, 25.01],
                        [121.46, 25.02],
                        [121.45, 25.01],
                    ]
                ],
                [
                    [
                        [121.51, 25.04],
                        [121.52, 25.04],
                        [121.52, 25.05],
                        [121.51, 25.04],
                    ]
                ],
            ],
        },
    )
    closed = _dataset(17, _PDF, title="Siraya villages")
    closed["resources"][0] |= {"url": "", "description": "未公開，意者請洽"}
    # Another lake has the name in the title.
    lake = _dataset(22, title="夢幻湖調查", notes="採樣地點：龍崎區。")
    located, texts = _located_samples()
    csv["resources"][0].update(
        size=123, created="2024-01-01", last_modified="2024-02-01"
    )
    table = _profile(csv, "CSV", "date rainfall_mm")
    if version >= 6:
        settings = {
            "encoding": "utf-8",
            "separator": ",",
            "header_line": 2,
            "column_count": 3,
            "certain": False,
        }
        table["csv_read"] = {
            **settings,
            "input_sha256": table["content_sha256"],
        }
        table["context"]["csv_layout"] = {**settings, "positions": [1, 3]}
    profiles = {
        csv["id"]: [table],
        pdf["id"]: [_profile(pdf, "PDF", "測站　觀測　月報")],
        **texts,
    }
    tail = ("b" * 254 + "@ ") * 50
    rows = [
        csv,
        pdf,
        county,
        partial,
        unknown,
        polygon,
        _aggregate_text(7, tail[: 43 * 256] + "Station summary"),
        _aggregate_text(8, tail + "Runoff station summary " * 12),
        *_geometry_samples(),
        *located,
        closed,
        lake,
    ]
    for number, title in enumerate(("Birds", "Rivers", "Forests"), 18):
        row = _dataset(number, _PDF, title=title)
        row["organization"]["id"] = _id(99)
        rows.append(row)
    return rows, profiles
