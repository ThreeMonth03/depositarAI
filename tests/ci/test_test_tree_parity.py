"""Test collection manifests and comparisons across the legacy test layout."""

import runpy
import subprocess
import sys
from argparse import Namespace
from pathlib import Path

import pytest

from scripts.ci import collect_test_tree as collector
from scripts.ci import compare_test_tree as comparator
from scripts.dev import remap_test_paths

pytestmark = pytest.mark.unit
HEADER = "tier\tjob\tprofile\tstatus\ttest_id\n"
OLD = "search/tests/test_a.py"
NEW = "tests/api/test_a.py"
RUN = "current-run"


@pytest.mark.parametrize("script", [collector, comparator, remap_test_paths])
def test_cli_help(script, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [script.__file__, "--help"])
    with pytest.raises(SystemExit) as result:
        runpy.run_path(script.__file__, run_name="__main__")
    assert result.value.code == 0
    assert "usage:" in capsys.readouterr().out


def compare(monkeypatch, path_map, before, after):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "compare",
            str(before),
            str(after),
            "--map",
            str(path_map),
            "--run-id",
            RUN,
        ],
    )
    return comparator.main()


def test_parity_evidence(tmp_path, monkeypatch, capsys):
    path_map = tmp_path / "map.tsv"
    before = tmp_path / "before.tsv"
    after = tmp_path / "after.tsv"
    path_map.write_text(f"old_path\tnew_path\n{OLD}\t{NEW}\n")
    header = f"run_id\t{RUN}\n{HEADER}"
    row = "unittest\tapi\ta\tpassed\t"
    before.write_text(header + row + "search.tests.test_a.Case.test_a\n")
    after.write_text(header + row + "tests.api.test_a.Case.test_a\n")
    assert compare(monkeypatch, path_map, before, after) == 0
    assert "Equal: 1 test records" in capsys.readouterr().out

    after.write_text(
        header + row.replace("passed", "skipped") + f"{NEW}::Case::test_a\n"
    )
    assert compare(monkeypatch, path_map, before, after) == 1
    assert "only before" in capsys.readouterr().err
    for content in (
        "bad\n",
        HEADER,
        HEADER + "bad\n",
        HEADER + "x\ty\tz\tbad\tname\n",
    ):
        before.write_text(f"run_id\t{RUN}\n{content}")
        assert compare(monkeypatch, path_map, before, after) == 2
    path_map.write_text("old_path\tnew_path\na\tc\nb\tc\n")
    assert compare(monkeypatch, path_map, before, after) == 2


def test_collection_errors(monkeypatch):
    monkeypatch.setattr(
        collector.subprocess,
        "check_output",
        lambda *args, **kwargs: "missing\0-m\0unit\0",
    )
    with pytest.raises(ValueError, match="does not exist"):
        collector.pytest_selection("test")
    with pytest.raises(ValueError, match="no collected tests"):
        list(collector.profile_rows([], "pytest", "test", "test"))


def test_collection_profiles_use_checkout_runners():
    lanes = collector.pytest_profiles()
    assert {"host-core", "runtime-docker", "oss-gateway-b"} <= lanes.keys()
    assert Path("tests") in lanes["core-unit"][1]
    profiles = collector.unittest_profiles()
    assert profiles["embedded-programs"] == (
        "tests.ci.test_programs_in_strings",
    )
    assert any(
        "tests.website_backend.test_shared_sessions" in selector
        for selectors in profiles.values()
        for selector in selectors
    )
    assert ("pytest", "core-unit", "core-unit") in list(
        collector.job_profiles()
    )


@pytest.fixture
def collection_checkout(tmp_path, monkeypatch):
    # The real hooks check for lane omissions before collecting any items.
    root = Path(collector.__file__).parents[2]
    ci = tmp_path / "scripts/ci"
    ci.mkdir(parents=True)
    (ci / "run-pytest.sh").write_bytes(
        (root / "scripts/ci/run-pytest.sh").read_bytes()
    )
    (tmp_path / "conftest.py").write_bytes((root / "conftest.py").read_bytes())
    (tmp_path / "pytest.ini").write_text(
        "[pytest]\ntestpaths = tests\naddopts = --import-mode=importlib\n"
        "markers = unit\n image\n image_dependency\n"
    )
    ci.joinpath("jobs.toml").write_text(
        '[jobs.fixture]\nsuites = ["pytest/core-unit", "unittest/sample"]\n'
        '[jobs.fixture.local]\nsuites = ["npm/example"]\n'
    )
    tmp_path.joinpath("Makefile").write_text(
        "fixture:\n\tpython -m scripts.ci.unittest_proof sample tests.test_a\n"
    )
    monkeypatch.setattr(collector, "UNITTEST_RUNNERS", ("Makefile",))
    monkeypatch.setattr(
        collector,
        "pytest_profiles",
        lambda: {
            "core-unit": collector.pytest_selection("core-unit"),
            "host-core": collector.pytest_selection("core-unit"),
        },
    )
    tests = tmp_path / "tests"
    tests.mkdir()
    tests.joinpath("test_a.py").write_text(
        "\n".join(
            [
                "import pytest",
                "import unittest",
                "pytestmark = pytest.mark.unit",
                "class Case(unittest.TestCase):",
                "    @unittest.skip('example')",
                "    def test_skipped(self): pass",
                "@pytest.mark.xfail(run=False)",
                "def test_untested(): pass",
                "@pytest.mark.image_dependency('fixture')",
                "def test_dependency(): pass",
            ]
        )
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    return tmp_path


def collect(monkeypatch, path, run_id):
    monkeypatch.setattr(
        sys, "argv", ["collect", str(path), "--run-id", run_id]
    )
    return collector.main()


@pytest.mark.parametrize("early", [True, False])
def test_failed_guard_refuses_previous_manifest(
    early, collection_checkout, monkeypatch, capsys
):
    before = collection_checkout / "before.tsv"
    after = collection_checkout / "after.tsv"
    path_map = collection_checkout / "map.tsv"
    path_map.write_text("old_path\tnew_path\n")
    assert collect(monkeypatch, after, "previous-run") == 0
    old_manifest = after.read_text()
    assert (
        "\tfixture\tsample\tskipped\ttests/test_a.py::Case::test_skipped"
        in old_manifest
    )
    assert (
        "\tprofile-runner\thost-core\tskipped\ttests/test_a.py::test_dependency"
        in old_manifest
    )
    assert (
        "\tfixture\tcore-unit\tselected\ttests/test_a.py::test_dependency"
        in old_manifest
    )
    before.write_text(old_manifest.replace("previous-run", RUN, 1))

    probe = collection_checkout / "tests/test_probe.py"
    source = (
        "import pytest\npytestmark = pytest.mark.image\n"
        "def test_probe(): pass\n"
        if early
        else "import pytest\npytestmark = pytest.mark.unit\n"
    )
    probe.write_text(source)
    assert collect(monkeypatch, after, RUN) == pytest.ExitCode.USAGE_ERROR
    expected = (
        "search-image does not collect" if early else "No collected tests"
    )
    assert expected in capsys.readouterr().err
    assert not after.exists()
    assert compare(monkeypatch, path_map, before, after) == 2

    after.write_text(old_manifest)
    assert compare(monkeypatch, path_map, before, after) == 2
    result = capsys.readouterr()
    assert "missing or stale manifest run ID" in result.err
    assert "Equal" not in result.out


def test_unmoved_node_id():
    assert comparator.normalize("office smoke", {}, {}) == "office smoke"


def test_runner_failure_preserves_diagnostic(tmp_path, monkeypatch):
    def fail(_items):
        raise subprocess.CalledProcessError(1, "runner")

    monkeypatch.setattr(collector, "record_rows", fail)
    with pytest.raises(pytest.UsageError, match="runner"):
        collector.Inventory(tmp_path / "unused", RUN).pytest_sessionfinish(
            Namespace(items=[], exitstatus=pytest.ExitCode.OK)
        )
