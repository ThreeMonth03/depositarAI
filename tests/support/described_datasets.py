"""Three invented datasets for the page that checks a description.

The first one has everything, the second one has many gaps, and the third one
has a very long title and ten files. They have the IDs of the first results of
the browser fixture, so a link on a card there leads to them.
"""

import json
from pathlib import Path

from depositarai.api.conversation.dataset_check import FILE_NAME
from depositarai.api.shared.config import Settings
from depositarai.conditions.completeness import completeness
from depositarai.conditions.found_facts import question
from depositarai.model_policy import ANSWER_MODEL_DIGEST
from depositarai.site import SITE
from tests.support.dataset_fixtures import csv_context
from tests.support.sealed_catalog_fixture import SealedCatalogFixture

COMPLETE, GAPS, LONG = (
    f"00000000-0000-0000-0000-{number:012d}" for number in (1, 2, 3)
)
_BAY = [[120.4, 23.5], [120.5, 23.5], [120.5, 23.6], [120.4, 23.6]]


def _file(dataset: int, number: int, **changes):
    return {
        "id": f"00000000-0000-4000-9000-{dataset:06d}{number:06d}",
        "name": f"File {number}",
        "format": "CSV",
        "url": f"https://files.example.org/{dataset}/{number}.csv",
        **changes,
    }


def _record(identifier: str, name: str, **changes):
    return {
        "id": identifier,
        "name": name,
        "private": False,
        "state": "active",
        "type": "dataset",
        "metadata_created": "2026-01-01T00:00:00",
        "metadata_modified": "2026-03-04T05:06:07",
        "license_id": "notspecified",
        "license_title": "License Not Specified",
        "resources": [],
        **changes,
    }


RECORDS = (
    _record(
        COMPLETE,
        "example-bay-water",
        title="範例灣水質監測",
        notes="每週在範例灣的五個測站量水溫、鹽度和溶氧量，"
        "每一列是一個測站在一天的結果。 聯絡信箱：bay@example.org",
        tags=[
            {"name": name}
            for name in ("水質", "鹽度", "海灣", "監測", "溶氧量")
        ],
        start_time="2021-01-04",
        end_time="2023-12-25",
        spatial=json.dumps(
            {"type": "Polygon", "coordinates": [[*_BAY, _BAY[0]]]}
        ),
        language=["zho", "eng"],
        data_type=["structured"],
        process_step="多參數水質儀在退潮後一小時內測量，每月校正一次。",
        license_id="cc-by",
        license_title="CC BY 4.0",
        organization={"id": "org-1", "name": "lab", "title": "範例海洋研究室"},
        resources=[
            _file(1, 1, name="2021-2022.csv"),
            _file(1, 2, name="2023.csv"),
            _file(1, 3, name="測站照片.pdf", format="PDF"),
        ],
    ),
    _record(
        GAPS,
        "example-stream-fish",
        title="民國112年範例溪魚類調查",
        notes="",
        resources=[
            _file(2, 1, name="fish.csv"),
        ],
    ),
    _record(
        LONG,
        "example-long-title",
        title="Hourly observations of air temperature, relative humidity, "
        "wind speed and solar radiation at the ten example mountain weather "
        "stations between the northern pass and the southern valley, "
        'including the "unverified" values of the first winter',
        notes="The stations measure every ten minutes, and each file has the "
        "hourly means of one station. A value of -999 means that the sensor "
        "failed. The heights of the stations are in the first file.",
        start_time="2019",
        language=["eng"],
        license_id="other",
        license_title="Other Licenses",
        organization={
            "id": "org-3",
            "name": "weather",
            "title": "Example Mountain Weather & Climate Group",
        },
        resources=[
            _file(3, number, name=f"station-{number:02d}.csv")
            for number in range(1, 11)
        ],
    ),
)
_BAY_COLUMNS = ["日期", "測站", "水溫", "鹽度", "溶氧量"]
_COLUMNS = {
    0: {1: _BAY_COLUMNS, 2: _BAY_COLUMNS},
    1: {1: ["1", "120.4512", "23.5034", "3", "12.5"]},
    2: {
        1: ["station", "elevation_m", "date", "hour", "temperature_celsius"]
        + ["relative_humidity_percent", "wind_speed_metres_per_second"]
        + ["wind_direction_degrees", "solar_radiation_watts_per_square_metre"]
        + ["precipitation_millimetres", "quality", "observer", "remarks"],
        2: ["date", "hour", "temperature_celsius"],
    },
}


def _reading(record: dict, number: int, columns: list[str]):
    file = record["resources"][number - 1]
    digest = "a" * 64
    return {
        "context": csv_context(
            f"{SITE.address}/dataset/{record['name']}",
            file["id"],
            file["name"],
            columns,
        ),
        "index_text": " ".join(columns),
        "profile_sha256": digest,
        "source_manifest_sha256": digest,
        "content_sha256": digest,
        "extractor_image_id": "sha256:" + digest,
        "extractor_source_sha256": digest,
        "acquired_at": 1_800_000_000,
        "truncated": False,
    }


FILES = {
    RECORDS[index]["id"]: [
        _reading(RECORDS[index], number, columns)
        for number, columns in files.items()
    ]
    for index, files in _COLUMNS.items()
}


class DescribedDatasets(SealedCatalogFixture):
    """A sealed catalog of such records, with the settings that read it."""

    def __init__(self, records=RECORDS, files=FILES, **settings):
        super().__init__(records, files=files)
        self.settings = Settings(
            "a" * 40,
            self.manifest_sha256,
            self.path,
            Path("/unused"),
            **settings,
        )

    def answer(self, folder: Path, quotes: dict[str, dict[str, str]]):
        """Write what a model found at night, by dataset and entry."""
        answers = {}
        for key, found in quotes.items():
            document = self.bundle.by_id[key]
            metadata = self.bundle.condition_metadata[key]
            display = self.bundle.display[key]
            missing = completeness(document, metadata, display)["missing"]
            asked = question(document, metadata, display, missing)
            assert asked
            answers[asked.digest(ANSWER_MODEL_DIGEST)] = found
        folder.mkdir(exist_ok=True)
        (folder / FILE_NAME).write_text(json.dumps(answers))
