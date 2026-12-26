"""Build and query a sealed catalog using only the API test dependencies."""

import hashlib
import json
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from operator import ge, gt, le, lt
from pathlib import Path
from typing import Any

from depositarai.catalog import geometry, spatial
from depositarai.catalog.build import builder
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.layout import MANIFEST_NAME


def _intersects(
    polygon: Sequence[Sequence[Sequence[float]]],
    shape: Mapping[str, Any] | None,
):
    """Use the catalog's intersection test without township tolerance."""
    if not shape:
        return False
    area = spatial._membership_rings(polygon)
    work = geometry.Work(uncapped=True)
    return any(
        spatial._intersects(
            line, spatial._membership_rings(part or (line,)), area, 0, work
        )
        for line, part in spatial._parts(shape)
    )


def evaluate(query: Mapping[str, Any], flat: Mapping[str, Any]):
    if "bool" in query:
        value = query["bool"]
        return (
            all(evaluate(q, flat) for q in value.get("filter", []))
            and all(evaluate(q, flat) for q in value.get("must", []))
            and not any(evaluate(q, flat) for q in value.get("must_not", []))
            and sum(evaluate(q, flat) for q in value.get("should", []))
            >= value.get("minimum_should_match", 0)
        )
    kind, values = next(iter(query.items()))
    if kind == "multi_match":
        # The fixture uses single words, without stemming or synonyms.
        assert values["type"] == "phrase"
        return any(
            values["query"] in flat.get(name.split("^")[0], "").split()
            for name in values["fields"]
        )
    field, expected = next(iter(values.items()))
    actual = flat.get(field)
    if kind == "ids":
        return flat["_id"] in expected
    if kind == "exists":
        return expected in flat and flat[expected] is not None
    # An array matches when any one of its values does.
    values = actual if isinstance(actual, list) else [actual]
    if kind == "term":
        return expected in values
    if kind == "terms":
        return any(value in expected for value in values)
    if kind == "geo_shape":
        assert expected["relation"] == "intersects"
        return _intersects(expected["shape"]["coordinates"], actual)
    if kind == "range":
        # One range matches when a single value meets all its bounds.
        compare = {"lt": lt, "lte": le, "gt": gt, "gte": ge}
        return any(
            value is not None
            and all(
                compare[op](value, limit) for op, limit in expected.items()
            )
            for value in values
        )
    raise AssertionError(kind)


def _record(number: int, name: str):
    return {
        "private": False,
        "state": "active",
        "type": "dataset",
        "id": "00000000-0000-4000-8000-%012d" % number,
        "name": name,
        "title": "第 %d 筆環境資料" % number,
        "notes": "雨量、溫度與觀測站 metadata",
        "organization": {"id": "org", "name": "lab", "title": "研究室"},
        "tags": [{"name": "氣候"}],
        "groups": [{"name": "環境"}],
        "license_id": "cc-by",
        "license_title": "CC BY",
        "metadata_created": "2026-01-01T00:00:00",
        "metadata_modified": "2026-01-02T00:00:00",
        "resources": [
            {
                "id": "resource-%d" % number,
                "name": "測站 CSV",
                "description": "逐時觀測",
                "format": "CSV",
                "mimetype": "text/csv",
            }
        ],
    }


class SealedCatalogFixture:
    def __init__(self, records: Iterable[Mapping[str, Any]]):
        self.temporary = tempfile.TemporaryDirectory()
        base = Path(self.temporary.name)
        source = base / "source.jsonl"
        source.write_bytes(
            b"".join(
                json.dumps(
                    row,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
                + b"\n"
                for row in records
            )
        )
        source.chmod(0o600)
        output = base / "bundles"
        output.mkdir(mode=0o700)
        result = builder.build_bundle(source, output)
        self.path = Path(result["bundle_path"])
        manifest = self.path / MANIFEST_NAME
        self.manifest_sha256 = hashlib.sha256(
            manifest.read_bytes()
        ).hexdigest()
        self.bundle = CatalogBundle.load(
            self.path, expected_manifest_sha256=self.manifest_sha256
        )

    def close(self):
        self.path.chmod(0o700)
        for child in self.path.iterdir():
            if not child.is_symlink():
                child.chmod(0o600)
        self.temporary.cleanup()
