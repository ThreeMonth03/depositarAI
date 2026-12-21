"""Check replay of edits and new fixtures against the committed test map."""

import sys
from pathlib import Path

import pytest

from scripts.dev import remap_test_paths as remap

pytestmark = pytest.mark.unit


def run(monkeypatch, mode, *paths):
    monkeypatch.setattr(sys, "argv", ["remap", mode, *paths])
    assert remap.main() == 0


def write(name, source):
    path = Path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)
    return path


def test_move_uses_subjects_and_preserves_historical_imports(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    historical = (
        "from tests.unit.catalog.test_query import CatalogQueryTests\n"
    )
    inputs = {
        "search/tests/test_conversation_turn_replies.py": (
            "from search.tests.fixtures import ConversationHTTPFixture\n"
        ),
        "search/tests/test_conversation_probe.py": (
            "from search.tests import web_fixture\n"
        ),
        "tests/unit/deployment/test_ci_probe.py": "# ci test\n",
        "tests/unit/deployment/fixtures/edge_tls_runbook.sh": "# fixture\n",
        "tests/unit/catalog/fixtures/produce_fess_v8.py": historical,
        "tests/unit/operations/metadata/test_probe.py": "# metadata test\n",
    }
    for name, source in inputs.items():
        write(name, source)
    fixture = "tests/unit/catalog/fixtures/produce_fess_v8.py"
    run(monkeypatch, "rewrite", fixture)
    assert Path(fixture).read_text() == historical
    run(monkeypatch, "move", *inputs)

    conversation = Path("tests/api/conversation")
    assert (
        conversation / "test_conversation_turn_replies.py"
    ).read_text() == (
        "from tests.support.dataset_fixtures import ConversationHTTPFixture\n"
    )
    assert (conversation / "test_conversation_probe.py").read_text() == (
        "from tests.support import web_fixture\n"
    )
    assert Path("tests/ci/test_ci_probe.py").is_file()
    assert Path(
        "tests/deployment/edge_tls/fixtures/edge_tls_runbook.sh"
    ).is_file()
    assert Path("tests/metadata_sync/test_probe.py").is_file()
    assert (
        Path("tests/catalog/fixtures/produce_fess_v8.py").read_text()
        == historical
    )
    assert all(not Path(name).exists() for name in inputs)


def test_rewrite_updates_path_data_without_moving_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = write(
        "baseline.json",
        '["tests/unit/operations/documents/test_source.py", '
        '"tests.unitary"]\n',
    )
    run(monkeypatch, "rewrite", str(path))
    assert path.read_text() == (
        '["tests/operations/documents/test_source.py", "tests.unitary"]\n'
    )


def test_unknown_flat_path_requires_subject(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    path = write(
        "search/tests/test_new_probe.py",
        "import search.tests.test_new_probe\n",
    )
    target = "tests/planning/test_new_probe.py"
    with pytest.raises(SystemExit, match="2"):
        run(monkeypatch, "move", str(path))
    assert "specify its subject folder" in capsys.readouterr().err
    run(monkeypatch, "move", str(path), "--to", f"{path}={target}")
    assert Path(target).read_text() == "import tests.planning.test_new_probe\n"


@pytest.mark.parametrize(
    ("path", "options", "diagnostic"),
    [
        ("../test.py", (), "checkout-relative"),
        ("missing.py", (), "regular file"),
        ("tests/unit/ci/test_probe.py", (), "already exists"),
        ("tests/unit/ci/test_probe.py", ("--to", "bad"), "OLD=NEW"),
    ],
)
def test_refuses_invalid_move(
    tmp_path, monkeypatch, capsys, path, options, diagnostic
):
    monkeypatch.chdir(tmp_path)
    old = write("tests/unit/ci/test_probe.py", "# original\n")
    new = write("tests/ci/test_probe.py", "# destination\n")
    with pytest.raises(SystemExit, match="2"):
        run(monkeypatch, "move", path, *options)
    assert diagnostic in capsys.readouterr().err
    assert old.read_text() == "# original\n"
    assert new.read_text() == "# destination\n"
