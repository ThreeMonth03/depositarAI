"""Check the source of a catalog build before the writer starts."""

import hashlib
import json
import tarfile
from pathlib import Path
from unittest.mock import patch

import pytest

from search.operations.catalog import existing_service, policy, vectors
from tests.support.language_fixture import language_bundle

pytestmark = pytest.mark.unit

REVISION = "a" * 40


@pytest.fixture
def job(tmp_path):
    """Provide the source mount and input file of a bootstrap Job."""
    fixture = language_bundle()
    source = tmp_path / "source"
    source.mkdir()
    (source / "module.py").write_text("value = 1\n")
    archive = source / ".source.tar"
    with tarfile.open(
        archive, "w", pax_headers={"comment": REVISION}
    ) as stream:
        stream.add(source / "module.py", arcname="module.py")
    inputs = tmp_path / "existing.json"
    inputs.write_text(
        json.dumps(
            {
                "revision": REVISION,
                "source_archive_sha256": hashlib.sha256(
                    archive.read_bytes()
                ).hexdigest(),
                "bundle": str(fixture.path),
                "manifest_sha256": fixture.manifest_sha256,
                "state": str(tmp_path / "state"),
                "embedding": {"batch_size": 8},
            }
        )
    )
    yield source, inputs
    fixture.close()


def stage(job):
    source, inputs = job
    with patch.object(
        vectors, "build", return_value={"revision": REVISION}
    ) as build:
        result = existing_service.stage(
            repo_root=source, existing_service=inputs, wall_seconds=60
        )
    return result, build


def test_the_approved_source_reaches_the_writer_with_its_bundle(job):
    result, build = stage(job)

    assert result == {
        "revision": REVISION,
        "operation": "stage-catalog",
        "source_revision": REVISION,
    }
    (context,), options = build.call_args
    assert options == {"wall_seconds": 60}
    assert context["service"]["revision"] == REVISION
    assert context["compose"] == {"batch_size": 8}
    expected = Path(context["service"]["bundle"]).name
    assert expected == "sha256-" + context["bundle"].bundle_id


def test_an_edited_source_stops_before_the_writer(job):
    (job[0] / "module.py").write_text("value = 2\n")

    with (
        patch.object(vectors, "build") as build,
        pytest.raises(policy.RuntimeError, match="source_mismatch"),
    ):
        existing_service.stage(
            repo_root=job[0], existing_service=job[1], wall_seconds=60
        )
    build.assert_not_called()
