"""Write the catalog of an invented site, to try the tools with."""

import json
from collections.abc import Sequence
from csv import DictReader
from pathlib import Path
from shutil import rmtree
from tempfile import TemporaryDirectory
from typing import Any

from depositarai.catalog.build.builder import build_bundle
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.export import export
from depositarai.serialization import compact_json

from .refresh.export import filter_facts

SITE = {
    "address": "https://ckan.example.org",
    "name": {"zh": "範例資料", "en": "Example Data"},
}
# As on a real site, some datasets lack a period or a licence, and an entry
# such as the last one is no dataset.
_DATASETS = """\
title|language|publisher|keyword|start_time|end_time|license_id|files
河川水溫|zho|Water Office|河川|2022|2024|cc-by|temperature.csv methods.pdf
River flow|eng|Water Office|river|2019|2024|cc-by|flow.csv
2024 年雨量|zho|Water Office|雨量||||rainfall.csv
海岸侵蝕調查|zho|Coast Institute|海岸|2024|2024|cc-by|beaches.csv
Coastal erosion survey|eng|Coast Institute|coast|2023|2024||profiles.csv
Coastal erosion maps|eng|Coast Institute|coast|2024|2024|cc-by|shoreline.tiff
噪音監測|zho|City|噪音|2023|2023|cc-zero|noise.csv
Street trees|eng|City|trees|||cc-zero|trees.csv trees.pdf
About this site|eng|City|||||
"""
# What the nightly refresh would find in some of the files: the names of the
# columns, whether these are all of them, and the text.
_CONTENTS = {
    "temperature.csv": ('["日期", "測站", "水溫"]', True, None),
    "beaches.csv": ('["日期", "海灘", "寬度"]', True, None),
    "profiles.csv": ('["date", "beach", "width"]', True, None),
    "methods.pdf": (None, None, "The water temperature is measured at noon."),
}


def write_example(folder: Path):
    """Write `datasets.json`, as CKAN would send it, and `catalog.sqlite`.

    The program must have started with this site.
    """
    try:
        folder.mkdir(parents=True)
    except FileExistsError:
        raise ValueError(
            "The folder for the example exists already. Name a new one."
        ) from None
    page = [
        _record(number, **row)
        for number, row in enumerate(
            DictReader(_DATASETS.splitlines(), delimiter="|"), 1
        )
    ]
    page[-1]["type"] = "info"
    reply = {"success": True, "result": {"count": len(page), "results": page}}
    text = json.dumps(reply, ensure_ascii=False, indent=2)
    try:
        (folder / "datasets.json").write_text(text, encoding="utf-8")
        _write_catalog(page[:-1], folder / "catalog.sqlite")
    except BaseException:
        # Half an example would be in the way of a second try.
        rmtree(folder, ignore_errors=True)
        raise


def _record(
    number: int,
    language: str,
    publisher: str,
    keyword: str,
    files: str,
    **fields: str,
) -> dict[str, Any]:
    return {
        "id": f"00000000-0000-4000-8000-{number:012d}",
        "name": f"example-{number}",
        "private": False,
        "state": "active",
        "type": "dataset",
        "notes": "Invented for this example.",
        "language": [language],
        "organization": {"title": f"Example {publisher}"},
        "keywords": [keyword],
        **fields,
        "resources": [
            {
                "id": f"00000000-0000-4000-9000-{number:06d}{place:06d}",
                "name": name,
                "format": name.rpartition(".")[2].upper(),
                "url": f"{SITE['address']}/files/{name}",
            }
            for place, name in enumerate(files.split(), 1)
        ],
    }


def _write_catalog(rows: Sequence[dict[str, Any]], output: Path):
    """Write the file that visitors of a site can download."""
    contents = [
        (file["format"], *_CONTENTS[file["name"]], row["id"], file["id"])
        for row in rows
        for file in row["resources"]
        if file["name"] in _CONTENTS
    ]
    with TemporaryDirectory() as temporary:
        source = Path(temporary, "source.jsonl")
        source.write_bytes(b"".join(compact_json(row) + b"\n" for row in rows))
        root = Path(temporary, "bundle")
        root.mkdir(mode=0o700)
        built = build_bundle(source, root)
        sealed = CatalogBundle.load(
            built["bundle_path"],
            expected_manifest_sha256=built["manifest_sha256"],
        ).condition_metadata
    filters = {key: filter_facts(row) for key, row in sealed.items()}
    export(rows, output, contents=contents, filters=filters)
