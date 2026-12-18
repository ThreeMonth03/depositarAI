"""Sanitized representatives of the frozen catalog used for the recipe gate."""

from search.catalog.metadata import DATASET_URL_PREFIX
from search.catalog.resources import resource_url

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
    dataset_url = DATASET_URL_PREFIX + row["name"]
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


def sample():
    csv = _dataset(
        1,
        _CSV,
        ("XLS", "csv", "text/csv"),
        title="河川測站逐月水位",
        notes="<b>觀測日期及流量</b> contact@depositarai.test",
        start_time="2020-01-01",
        end_time="2020-12-31",
        spatial={"type": "Point", "coordinates": [121.52, 25.04]},
    )
    pdf = _dataset(
        2,
        _PDF,
        ("", "zip", "application/zip"),
        title="110年1月月報",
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
        tags=[{"name": "花蓮縣"}],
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
    profiles = {
        csv["id"]: [_profile(csv, "CSV", "date rainfall_mm")],
        pdf["id"]: [_profile(pdf, "PDF", "測站　觀測　月報")],
    }
    return [csv, pdf, county, partial, unknown, polygon], profiles
