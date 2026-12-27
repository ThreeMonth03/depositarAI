import json
import os
import re
import shutil
import struct
import subprocess
import sys
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path
from tarfile import open as open_tar
from typing import Any
from unittest.mock import Mock

import pytest

from depositarai.catalog import embedding, steps
from depositarai.catalog.build import identity, storage
from depositarai.catalog.build.identity import (
    RECIPE_VERSION,
    SAMPLE_SHA256,
    validate_recipe_version,
)
from depositarai.catalog.build.policy import BundleError as BuildError
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.codec import (
    UnsupportedEmbeddingIdentity,
    gzip_embedding_field,
    manifest_line,
    matches_catalog,
    verify_bundle_identity,
)
from depositarai.catalog.errors import BundleError
from depositarai.catalog.policy import (
    recipe_source_identity,
    valid_bundle_builder,
)
from depositarai.operations.catalog import build_inputs, chunks, reuse
from depositarai.operations.shared.paths import repository_root
from scripts.ci.source import catalog_recipe_output
from scripts.ci.source.catalog_recipe_check import (
    IDENTITY,
    OPENSEARCH_DOCKERFILE,
    OPENSEARCH_SETTINGS,
    check_recipe,
)
from scripts.ci.source.catalog_recipe_output import build_sample, sample_digest

ROOT = repository_root()
ROLLBACK_BASE = "f22aff56385a1ba89f0d37b6a3e9bfcb275c97ce"
VERSIONED_ROLLBACK_BASE = "49660f2caf52c7c382cc5c58823e3e535f146011"
STOPWORDS = "deploy/config/opensearch/dictionary/en/stopwords.txt"


def _run(root: Path, args: Sequence[str], **kwargs: Any):
    return subprocess.run(
        args, cwd=root, text=True, capture_output=True, timeout=30, **kwargs
    )


def _git(root: Path, *args: str):
    return _run(
        root,
        [
            "git",
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@depositarai.test",
            *args,
        ],
        check=True,
    ).stdout.strip()


def _commit(root: Path, message: str):
    _git(root, "add", ".")
    _git(root, "commit", "-qm", message)
    return _git(root, "rev-parse", "HEAD")


def _check(root: Path, base: str, head: str):
    return _run(
        root,
        [
            sys.executable,
            "-B",
            "-m",
            "scripts.ci.source.catalog_recipe_check",
        ],
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(
                (str(root / "src"), os.environ["PYTHONPATH"])
            ),
            "CI_BASE_SHA": base,
            "CI_HEAD_SHA": head,
        },
    )


def test_sample_exercises_repeated_descriptions_and_csv_layout(tmp_path):
    built = build_sample(tmp_path)
    bundle = CatalogBundle.load(
        built["bundle_path"],
        expected_manifest_sha256=built["manifest_sha256"],
        retain_display=True,
    )
    repeated = [
        row for row in bundle.display.values() if row["repeated_descriptions"]
    ]
    assert len(repeated) == 3
    assert any(
        "csv_layout" in file
        for row in bundle.documents
        for file in row["resource_context"]
    )


def test_sample_matches_recorded_recipe(monkeypatch: pytest.MonkeyPatch):
    # It must be the same on every machine.
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    assert sample_digest() == SAMPLE_SHA256


@pytest.fixture
def recipe_repo(tmp_path: Path):
    shutil.copytree(
        ROOT / "src/depositarai",
        tmp_path / "src/depositarai",
        ignore=shutil.ignore_patterns("__pycache__", "tests"),
    )
    scripts = tmp_path / "scripts/ci"
    scripts.mkdir(parents=True)
    for name in (
        "source/catalog_recipe_check.py",
        "source/catalog_recipe_output.py",
        "source/catalog_recipe_sample.py",
    ):
        (scripts / name).parent.mkdir(exist_ok=True)
        shutil.copyfile(ROOT / "scripts/ci" / name, scripts / name)
    for path in (OPENSEARCH_DOCKERFILE, OPENSEARCH_SETTINGS, STOPWORDS):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, target)
    _git(tmp_path, "init", "--quiet")
    return tmp_path, _commit(tmp_path, "Base")


def _replace(path: Path, before: str, after: str):
    original = path.read_text(encoding="utf-8")
    assert before in original
    path.write_text(original.replace(before, after, 1), encoding="utf-8")


def test_changed_projection_requires_bump(recipe_repo: tuple[Path, str]):
    root, base = recipe_repo
    _replace(
        root / "src/depositarai/conditions/predicates.py",
        'result[choice.name + "_known"] = bool(choice.values(result))',
        'result[choice.name + "_known"] = not choice.values(result)',
    )
    head = _commit(root, "Change indexed language flag")
    result = _check(root, base, head)
    assert result.returncode != 0
    assert "sample output changed" in result.stderr


def test_query_and_operator_comment_edits_keep_version(
    recipe_repo: tuple[Path, str],
):
    root, base = recipe_repo
    names = root / "src/depositarai/catalog/region_data/features.tsv"
    names.write_text("Q1\triver\t青溪\tBlue River\t\t\n", encoding="utf-8")
    path = root / "src/depositarai/operations/metadata_sync/sync.py"
    path.write_bytes(path.read_bytes() + b"\n# Editorial update\n")
    dockerfile = root / OPENSEARCH_DOCKERFILE
    _replace(dockerfile, "# syntax=", "# Editorial update\n# syntax=")
    _replace(dockerfile, "# check=error=true", "# check=error=false")
    _replace(
        root / "src/depositarai/conditions/query.py",
        'return "absent" if meta["formats_complete"] else "unknown"',
        'return "unknown"',
    )
    result = _check(root, base, _commit(root, "Query and editorial updates"))
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("path", "row"),
    [
        ("catalog/region_data/places.tsv", "麟洛車站\tplace\t10013070\n"),
        ("catalog/geo_data/areas.json", '"連江縣"'),
        ("operations/catalog/chunk_unicode.txt", " 30-39"),
    ],
)
def test_a_changed_data_file_requires_bump(
    recipe_repo: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    row: str,
):
    root, base = recipe_repo
    monkeypatch.chdir(root)
    _replace(root / "src/depositarai" / path, row, "")
    head = _commit(root, "Change a row that the sample doesn't contain")
    with pytest.raises(ValueError, match=f"{path} needs a version bump"):
        check_recipe(base, head, lambda: SAMPLE_SHA256)

    _replace(
        root / IDENTITY,
        f"RECIPE_VERSION = {RECIPE_VERSION}",
        f"RECIPE_VERSION = {RECIPE_VERSION + 1}",
    )
    head = _commit(root, "Raise the version")
    check_recipe(base, head, lambda: SAMPLE_SHA256)


@pytest.mark.parametrize(
    "path",
    [
        STOPWORDS,
        OPENSEARCH_SETTINGS,
        OPENSEARCH_DOCKERFILE,
        "deploy/docker/opensearch/.dockerignore",
    ],
)
def test_opensearch_analysis_changes_require_bump(
    recipe_repo: tuple[Path, str], path: str, monkeypatch: pytest.MonkeyPatch
):
    root, base = recipe_repo
    monkeypatch.chdir(root)
    target = root / path
    source = target.read_text(encoding="utf-8") if target.exists() else ""
    if path == OPENSEARCH_DOCKERFILE:
        source, edits = re.subn(
            r"(?m)^(FROM \S+@sha256:)[0-9a-f]{64}",
            r"\g<1>" + "f" * 64,
            source,
            count=1,
        )
        assert edits == 1
    elif path == OPENSEARCH_SETTINGS:
        source += "\nindices.analysis.hunspell.dictionary.lazy: true\n"
    else:
        source += "\nexample\n"
    target.write_text(source, encoding="utf-8")
    head = _commit(root, "Update OpenSearch input")
    with pytest.raises(
        ValueError, match="OpenSearch image inputs or analysis files"
    ):
        check_recipe(base, head, lambda: SAMPLE_SHA256)

    _replace(
        root / IDENTITY,
        f"RECIPE_VERSION = {RECIPE_VERSION}",
        f"RECIPE_VERSION = {RECIPE_VERSION + 1}",
    )
    head = _commit(root, "Bump recipe version")
    assert check_recipe(base, head, lambda: SAMPLE_SHA256) == (
        RECIPE_VERSION + 1,
        SAMPLE_SHA256,
    )


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("USER 1000:1000", "USER 1001:1001"),
        ("RUN <<EOF\ntrue\nEOF", "RUN <<EOF\nfalse\nEOF"),
    ],
)
def test_opensearch_build_instruction_changes_require_bump(
    recipe_repo: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
    before: str,
    after: str,
):
    root, base = recipe_repo
    monkeypatch.chdir(root)
    dockerfile = root / OPENSEARCH_DOCKERFILE
    if before not in dockerfile.read_text():
        dockerfile.write_text(before + "\n" + dockerfile.read_text())
        base = _commit(root, "Add Dockerfile fixture instruction")
    _replace(dockerfile, before, after)
    head = _commit(root, "Change Dockerfile instruction")
    with pytest.raises(ValueError, match="needs a version bump"):
        check_recipe(base, head, lambda: SAMPLE_SHA256)


@pytest.mark.parametrize(
    ("path", "before", "after"),
    [
        ("build/normalize.py", "512_000", "511_999"),
        ("geometry_limits.py", "65_536", "65_535"),
        ("geometry_limits.py", "2_048", "2_047"),
        ("geometry_limits.py", "256", "255"),
    ],
)
def test_tightening_sample_bound_requires_bump(
    recipe_repo: tuple[Path, str], path: str, before: str, after: str
):
    root, base = recipe_repo
    _replace(root / "src/depositarai/catalog" / path, before, after)
    result = _check(root, base, _commit(root, "Tighten bound"))
    assert result.returncode != 0
    assert "sample output changed" in result.stderr


def test_recorded_fingerprint_changes_require_bump(
    recipe_repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
):
    root, base = recipe_repo
    monkeypatch.chdir(root)
    _replace(root / IDENTITY, SAMPLE_SHA256, "a" * 64)
    head = _commit(root, "Record different digest")
    with pytest.raises(
        ValueError, match="recorded sample needs a version bump"
    ):
        check_recipe(base, head, lambda: SAMPLE_SHA256)


def test_bumped_recipe_rejects_stale_fingerprint(
    recipe_repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
):
    root, base = recipe_repo
    monkeypatch.chdir(root)
    _replace(
        root / IDENTITY,
        f"RECIPE_VERSION = {RECIPE_VERSION}",
        f"RECIPE_VERSION = {RECIPE_VERSION + 1}",
    )
    head = _commit(root, "Bump version")
    with pytest.raises(ValueError, match="sample output changed"):
        check_recipe(base, head, lambda: "a" * 64)
    assert check_recipe(base, head, lambda: SAMPLE_SHA256) == (
        RECIPE_VERSION + 1,
        SAMPLE_SHA256,
    )
    with pytest.raises(ValueError, match="version went backwards"):
        _git(root, "switch", "--detach", base)
        check_recipe(head, base, lambda: SAMPLE_SHA256)


@pytest.mark.parametrize(
    "rollback_base", [ROLLBACK_BASE, VERSIONED_ROLLBACK_BASE]
)
def test_previous_release_reader_loads_written_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rollback_base: str
):
    # It refuses what a newer step finds. release.md says how to go back.
    known = [step for step in steps.STEPS if step.since < 3]
    monkeypatch.setattr(steps, "STEPS", known)
    # The rollback readers predate both CSV layouts and repeated descriptions.
    monkeypatch.setattr(identity, "RECIPE_VERSION", 2)
    monkeypatch.setattr(catalog_recipe_output, "RECIPE_VERSION", 2)
    built = build_sample(tmp_path)
    manifest = built["manifest"]
    legacy_tree = tmp_path / "legacy"
    legacy_tree.mkdir()
    old_search = subprocess.check_output(
        [
            "git",
            "--no-replace-objects",
            "archive",
            rollback_base,
            "search/catalog",
            "search/serialization.py",
            "search/__init__.py",
        ],
        cwd=ROOT,
        timeout=30,
    )
    with open_tar(fileobj=BytesIO(old_search)) as archive:
        archive.extractall(legacy_tree, filter="data")
    result = _run(
        legacy_tree,
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            "from pathlib import Path; import sys; "
            "sys.path.insert(0, str(Path.cwd())); "
            "from search.catalog import bundle as legacy; "
            "assert Path(legacy.__file__).resolve() == "
            "Path.cwd() / 'search/catalog/bundle.py'; "
            "bundle = legacy.CatalogBundle.load(Path(sys.argv[1]), "
            "expected_manifest_sha256=sys.argv[2]); "
            "print(bundle.bundle_id, len(bundle.documents))",
            built["bundle_path"],
            built["manifest_sha256"],
        ],
        check=True,
    )
    assert result.stdout.strip() == (
        f"{built['bundle_id']} {manifest['dataset_count']}"
    )
    bundle = CatalogBundle.load(
        Path(built["bundle_path"]),
        expected_manifest_sha256=built["manifest_sha256"],
    )
    assert bundle.embedding_identity == chunks.embedding_identity({})
    with pytest.raises(BundleError, match="recipe version mismatch"):
        CatalogBundle.load(
            Path(built["bundle_path"]),
            expected_manifest_sha256=built["manifest_sha256"],
            expected_recipe_version=RECIPE_VERSION + 1,
        )
    builder = manifest["builder"]
    assert builder["source_sha256"] == recipe_source_identity(2)
    assert not valid_bundle_builder(dict(builder, recipe_version=True))
    assert not valid_bundle_builder(
        dict(builder, source_sha256=recipe_source_identity(0))
    )


@pytest.mark.parametrize(
    ("payload", "length_delta"),
    [
        (b"{", 0),
        (b"[]", 0),
        (b"{}", 0),
        (b"{}", 1),
        (b'{"version":true}', 0),
        (b'{"version":1,"model":"fixture","model_digest":4}', 0),
    ],
)
def test_reader_rejects_malformed_embedding_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    payload: bytes,
    length_delta: int,
):
    _use_embedding_payload(monkeypatch, payload, length_delta=length_delta)
    built = build_sample(tmp_path)
    with pytest.raises(BundleError, match="catalog embedding identity"):
        CatalogBundle.load(
            Path(built["bundle_path"]),
            expected_manifest_sha256=built["manifest_sha256"],
        )


def _use_embedding_payload(
    monkeypatch: pytest.MonkeyPatch, payload: bytes, *, length_delta: int = 0
):
    extra = (
        struct.pack(
            "<H2sH", len(payload) + 4, b"DI", len(payload) + length_delta
        )
        + payload
    )
    monkeypatch.setattr(storage, "gzip_embedding_field", lambda _: extra)


@pytest.mark.parametrize("version", [1, 2, 3])
def test_newer_embedding_payload_loads_but_cannot_reuse_vectors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: int
):
    current = chunks.embedding_identity({})
    known = current._asdict() if version < 3 else {}
    if version == 1:
        del known["dimensions"], known["query_prefix"]
    payload = json.dumps({**known, "version": version, "extra": "x" * 512})
    _use_embedding_payload(monkeypatch, payload.encode())
    built = build_sample(tmp_path)
    path = Path(built["bundle_path"])
    digest = built["manifest_sha256"]
    bundle = CatalogBundle.load(path, expected_manifest_sha256=digest)
    assert bundle.embedding_identity is UnsupportedEmbeddingIdentity.PAYLOAD
    assert not matches_catalog(
        bundle.embedding_identity, embedding.MODEL_DIGEST
    )
    client = Mock()
    donor, _ = reuse.routed_lookup(
        client, bundle, {"bundle_path": path, "manifest": digest}, current
    )
    assert all(
        donor(row["dataset_id"], chunks.split(row["content"])) is None
        for row in bundle.documents
    )
    assert client.mock_calls == []


@pytest.mark.parametrize("version", [None, 1])
def test_embedding_without_dimensions_or_prefix_keeps_its_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: int | None
):
    current = chunks.embedding_identity(
        {embedding.CATALOG_MANIFEST: embedding.C1_MODEL_DIGEST}
    )
    fields = current._asdict()
    del fields["dimensions"], fields["query_prefix"]
    if version is not None:
        fields["version"] = version
    _use_embedding_payload(monkeypatch, json.dumps(fields).encode())
    built = build_sample(tmp_path)
    bundle = CatalogBundle.load(
        Path(built["bundle_path"]),
        expected_manifest_sha256=built["manifest_sha256"],
    )
    assert bundle.embedding_identity == current

    assert matches_catalog(
        bundle.embedding_identity, embedding.C1_MODEL_DIGEST
    )
    assert not matches_catalog(
        bundle.embedding_identity, embedding.MODEL_DIGEST
    )


@pytest.mark.parametrize(
    "change",
    [
        {"dimensions": True},
        {"dimensions": 0},
        {"query_prefix": 4},
        {"query_prefix": "bad\n"},
    ],
)
def test_invalid_query_profile_is_rejected(change):
    identity = chunks.embedding_identity({})._replace(**change)
    with pytest.raises(BundleError, match="catalog embedding identity"):
        gzip_embedding_field(identity)


def test_writer_rejects_oversized_embedding_identity():
    oversized = chunks.embedding_identity({})._replace(model="界" * 180)
    with pytest.raises(BundleError, match="catalog embedding identity"):
        gzip_embedding_field(oversized)


def test_writer_context_admits_the_bundle_recipe_version(tmp_path: Path):
    built = build_sample(tmp_path)
    service = {
        "bundle": built["bundle_path"],
        "manifest_sha256": built["manifest_sha256"],
        "state": str(tmp_path),
        "embedding": {},
    }
    context = build_inputs.service_context(
        service, expected_recipe_version=RECIPE_VERSION
    )
    assert context["bundle"].bundle_id == built["bundle_id"]
    with pytest.raises(BundleError, match="recipe version mismatch"):
        build_inputs.service_context(
            service, expected_recipe_version=RECIPE_VERSION + 1
        )


def test_sealed_manifest_requires_a_line_terminator():
    with pytest.raises(BundleError, match="newline-terminated JSON record"):
        manifest_line(b"{}")


@pytest.mark.parametrize(
    ("value", "error"),
    [
        (None, "content identity is invalid"),
        (object(), "cannot be reproduced"),
    ],
)
def test_sealed_manifest_refuses_an_unverifiable_bundle_identity(
    value: object, error: str
):
    with pytest.raises(BundleError, match=error):
        verify_bundle_identity({"bundle_id": "0" * 64, "field": value})


@pytest.mark.parametrize("version", [0, True, RECIPE_VERSION + 1, 2**64])
def test_writer_rejects_invalid_recipe_version(version: int):
    with pytest.raises(BuildError, match="recipe version is invalid"):
        validate_recipe_version(version)
