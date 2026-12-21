"""Check admission of incomplete records in the offline boundary generator."""

from hashlib import sha256
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.dedicated,
    pytest.mark.geo_maintenance,
]


@pytest.mark.parametrize(
    ("record", "shape"), [(None, object()), ({"COUNTYID": "A"}, None)]
)
def test_incomplete_shape_record(tmp_path, monkeypatch, record, shape):
    from scripts import build_area_boundaries as builder

    prefix = "county"
    source = tmp_path / "source.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr(prefix + ".shp", b"")
        archive.writestr(prefix + ".dbf", b"")

    digest = sha256(source.read_bytes()).hexdigest()
    monkeypatch.setitem(
        builder.SOURCES, prefix, ("COUNTYID", "COUNTYNAME", 1, digest)
    )
    entry = SimpleNamespace(record=record, shape=shape)
    reader = SimpleNamespace(iterShapeRecords=lambda: iter([entry]))
    monkeypatch.setattr(builder.shapefile, "Reader", lambda **_: reader)
    with pytest.raises(ValueError, match="shapefile record is incomplete"):
        builder.boundary_rows(source, prefix)
