import os
import shutil
import subprocess
import sys
from pathlib import Path

from scripts.ci.catalog_recipe_output import sample_digest
from search.catalog.build.identity import SAMPLE_SHA256

ROOT = Path(__file__).resolve().parents[3]
INPUT = "search/catalog/build/normalize.py"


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


def test_recipe_edit_requires_a_bump_or_identical_sample(tmp_path):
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
    _git(tmp_path, "init", "--quiet")
    base = _commit(tmp_path, "Base")
    path = tmp_path / INPUT
    original = path.read_text(encoding="utf-8")

    path.write_text(original + "\n# Editorial update\n", encoding="utf-8")
    no_change = _check(tmp_path, base, _commit(tmp_path, "Editorial update"))
    assert no_change.returncode == 0, no_change.stderr

    path.write_text(
        original.replace(
            '{"data", "dataset",', '{"observations", "data", "dataset",'
        ),
        encoding="utf-8",
    )
    changed = _check(tmp_path, base, _commit(tmp_path, "Change search tags"))
    assert changed.returncode != 0
    assert "sample output changed" in changed.stderr
