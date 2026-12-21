import os
import re
import shutil
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from tarfile import open as open_tar

import pytest

from scripts.ci.catalog_recipe_output import build_sample, sample_digest
from scripts.ci.catalog_summary import (
    IDENTITY,
    OPENSEARCH_DOCKERFILE,
    OPENSEARCH_SETTINGS,
    check_recipe,
)
from search.catalog.build.identity import (
    RECIPE_VERSION,
    SAMPLE_SHA256,
    validate_recipe_version,
)
from search.catalog.build.policy import BundleError as BuildError
from search.catalog.bundle import BundleError, CatalogBundle
from search.catalog.policy import recipe_source_identity, valid_bundle_builder

ROOT = Path(__file__).resolve().parents[3]
ROLLBACK_BASE = "f22aff56385a1ba89f0d37b6a3e9bfcb275c97ce"
STOPWORDS = "deploy/config/opensearch/dictionary/en/stopwords.txt"


def _run(root, args, **kwargs):
    return subprocess.run(
        args, cwd=root, text=True, capture_output=True, timeout=30, **kwargs
    )


def _git(root, *args):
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


def _commit(root, message):
    _git(root, "add", ".")
    _git(root, "commit", "-qm", message)
    return _git(root, "rev-parse", "HEAD")


def _check(root, base, head):
    return _run(
        root,
        [sys.executable, "-B", "-m", "scripts.ci.catalog_summary", "--check"],
        env=dict(os.environ, CI_BASE_SHA=base, CI_HEAD_SHA=head),
    )


def test_sample_matches_recorded_recipe():
    assert sample_digest() == SAMPLE_SHA256


@pytest.fixture
def recipe_repo(tmp_path):
    shutil.copytree(
        ROOT / "search",
        tmp_path / "search",
        ignore=shutil.ignore_patterns("__pycache__", "tests"),
    )
    scripts = tmp_path / "scripts/ci"
    scripts.mkdir(parents=True)
    for name in (
        "catalog_summary.py",
        "catalog_recipe_output.py",
        "catalog_recipe_sample.py",
    ):
        shutil.copyfile(ROOT / "scripts/ci" / name, scripts / name)
    for path in (OPENSEARCH_DOCKERFILE, OPENSEARCH_SETTINGS, STOPWORDS):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, target)
    _git(tmp_path, "init", "--quiet")
    return tmp_path, _commit(tmp_path, "Base")


def _replace(path, before, after):
    original = path.read_text(encoding="utf-8")
    assert before in original
    path.write_text(original.replace(before, after, 1), encoding="utf-8")


def test_query_and_operator_comment_edits_keep_version(recipe_repo):
    root, base = recipe_repo
    path = root / "search/operations/metadata/sync.py"
    path.write_bytes(path.read_bytes() + b"\n# Editorial update\n")
    dockerfile = root / OPENSEARCH_DOCKERFILE
    dockerfile.write_bytes(b"# Editorial update\n" + dockerfile.read_bytes())
    _replace(
        root / "search/planning/conditions.py",
        "partial_endpoints=True",
        "partial_endpoints=False",
    )
    result = _check(root, base, _commit(root, "Query and editorial updates"))
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "path", [STOPWORDS, OPENSEARCH_SETTINGS, OPENSEARCH_DOCKERFILE]
)
def test_opensearch_analysis_changes_require_bump(
    recipe_repo, path, monkeypatch
):
    root, base = recipe_repo
    monkeypatch.chdir(root)
    target = root / path
    source = target.read_text(encoding="utf-8")
    if path == OPENSEARCH_DOCKERFILE:
        source, edits = re.subn(
            r"(?<=@sha256:)[0-9a-f]{64}", "f" * 64, source, count=1
        )
        assert edits == 1
    elif path == OPENSEARCH_SETTINGS:
        source += "\nindices.analysis.hunspell.dictionary.lazy: true\n"
    else:
        source += "\nexample\n"
    target.write_text(source, encoding="utf-8")
    head = _commit(root, "Update OpenSearch input")
    with pytest.raises(
        ValueError, match="OpenSearch analysis files or its base"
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
    ("path", "before", "after"),
    [
        ("build/normalize.py", "512_000", "511_999"),
        ("geometry_limits.py", "65_536", "65_535"),
        ("geometry_limits.py", "2_048", "2_047"),
        ("geometry_limits.py", "256", "255"),
    ],
)
def test_tightening_sample_bound_requires_bump(
    recipe_repo, path, before, after
):
    root, base = recipe_repo
    _replace(root / "search/catalog" / path, before, after)
    result = _check(root, base, _commit(root, "Tighten bound"))
    assert result.returncode != 0
    assert "sample output changed" in result.stderr


def test_recorded_fingerprint_changes_require_bump(recipe_repo, monkeypatch):
    root, base = recipe_repo
    monkeypatch.chdir(root)
    _replace(root / IDENTITY, SAMPLE_SHA256, "a" * 64)
    head = _commit(root, "Record different digest")
    with pytest.raises(
        ValueError, match="recorded sample needs a version bump"
    ):
        check_recipe(base, head, lambda: SAMPLE_SHA256)


def test_bumped_recipe_rejects_stale_fingerprint(recipe_repo, monkeypatch):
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


def test_gate_accepts_upgrade_from_legacy(recipe_repo, monkeypatch):
    root, versioned = recipe_repo
    monkeypatch.chdir(root)
    identity = root / IDENTITY
    identity.write_text("# Legacy recipe identity\n", encoding="utf-8")
    legacy = _commit(root, "Legacy base")
    _git(root, "switch", "--detach", versioned)
    assert check_recipe(legacy, versioned, lambda: SAMPLE_SHA256) == (
        RECIPE_VERSION,
        SAMPLE_SHA256,
    )


def test_previous_release_reader_loads_written_bundle(tmp_path):
    built = build_sample(tmp_path)
    manifest = built["manifest"]
    legacy_tree = tmp_path / "legacy"
    legacy_tree.mkdir()
    old_search = subprocess.check_output(
        [
            "git",
            "--no-replace-objects",
            "archive",
            ROLLBACK_BASE,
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
    with pytest.raises(BundleError, match="recipe version mismatch"):
        CatalogBundle.load(
            Path(built["bundle_path"]),
            expected_manifest_sha256=built["manifest_sha256"],
            expected_recipe_version=RECIPE_VERSION + 1,
        )
    builder = manifest["builder"]
    assert builder["source_sha256"] == recipe_source_identity(RECIPE_VERSION)
    assert not valid_bundle_builder(dict(builder, recipe_version=True))
    assert not valid_bundle_builder(
        dict(builder, source_sha256=recipe_source_identity(0))
    )


@pytest.mark.parametrize("version", [0, True, RECIPE_VERSION + 1, 2**64])
def test_writer_rejects_invalid_recipe_version(version):
    with pytest.raises(BuildError, match="recipe version is invalid"):
        validate_recipe_version(version)
