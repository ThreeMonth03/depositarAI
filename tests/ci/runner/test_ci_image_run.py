"""Check how make test and make format run commands in the CI image."""

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner import ci_image, ci_image_dev, ci_image_run, ci_job

ROOT = repository_root()
IMAGE = "sha256:" + "a" * 64


def mounts(argv):
    return {
        argv[index + 1] for index, word in enumerate(argv) if word == "--mount"
    }


@pytest.mark.parametrize(
    ("variable", "tests"),
    [
        ({}, ["tests"]),
        (
            {
                "TESTS": "tests/http_server "
                "tests/ci/runner/test_ci_scope.py::test[$x]"
            },
            [
                "tests/http_server",
                "tests/ci/runner/test_ci_scope.py::test[$x]",
            ],
        ),
        (
            {
                "TESTS": "'tests/ci/runner/test_ci_scope.py::test[a b]' "
                "tests/http_server"
            },
            [
                "tests/ci/runner/test_ci_scope.py::test[a b]",
                "tests/http_server",
            ],
        ),
    ],
)
def test_make_test_runs_the_named_tests(monkeypatch, variable, tests):
    monkeypatch.delenv("TESTS", raising=False)
    for name, value in variable.items():
        monkeypatch.setenv(name, value)
    profile, command = ci_image_run.selected_command("test")
    # The jobs that CI runs these tests in name the same environment.
    assert profile == ci_job.manifest(ROOT)["core-host"]["profile"]
    assert command[command.index("loadgroup") + 1 :] == tests


@pytest.mark.parametrize(
    ("tests", "names"),
    [
        ("web/tests", []),
        (
            "web/tests/search.spec.ts web/tests/privacy.spec.ts",
            ["tests/search.spec.ts", "tests/privacy.spec.ts"],
        ),
    ],
)
def test_make_test_runs_browser_specs_like_their_job(
    monkeypatch, tests, names
):
    monkeypatch.setenv("TESTS", tests)
    profile, command = ci_image_run.selected_command("test")
    job = ci_job.manifest(ROOT)["private-website-browser"]
    assert profile == job["profile"]
    assert command == [*job["command"].split(), *names]


@pytest.mark.parametrize(
    ("tests", "message"),
    [
        ("web/tests/search.spec.ts tests/http_server", "separately"),
        ("web/tests/nothing.spec.ts", "does not exist"),
        ("web/tests/gateway.spec.ts", "LANES=private-website-nginx"),
    ],
)
def test_make_test_refuses_specs_that_it_cannot_run(
    monkeypatch, tests, message
):
    monkeypatch.setenv("TESTS", tests)
    with pytest.raises(ValueError, match=message):
        ci_image_run.selected_command("test")


def test_pictures_are_copied_with_their_folders(tmp_path, monkeypatch):
    monkeypatch.setattr(ci_image, "ROOT", tmp_path)
    picture = tmp_path / "web/test-results/ui-preview/home.png"
    picture.parent.mkdir(parents=True)
    picture.write_bytes(b"picture")
    ci_image_run.copy_pictures(tmp_path / "shots")
    copy = tmp_path / "shots/ui-preview/home.png"
    assert copy.read_bytes() == b"picture"


def test_make_test_names_a_missing_file(monkeypatch, capsys):
    monkeypatch.setenv(
        "TESTS", "tests/http_server tests/http_server/test_nothing.py"
    )
    monkeypatch.setattr(ci_image_run.sys, "argv", ["ci_image_run", "test"])
    stop_on_signals = Mock()
    monkeypatch.setattr(ci_image_dev, "stop_on_signals", stop_on_signals)
    assert ci_image_run.main() == 1
    # Without this, Ctrl-C ends only the Docker client.
    stop_on_signals.assert_called_once_with()
    message = "make test: tests/http_server/test_nothing.py does not exist\n"
    assert capsys.readouterr().err == message


@pytest.mark.parametrize(("ruff", "runs"), [(0, 2), (1, 1)])
def test_make_format_also_renews_the_generated_page_files(
    monkeypatch, tmp_path, ruff, runs
):
    monkeypatch.setattr(ci_image_run.sys, "argv", ["ci_image_run", "format"])
    monkeypatch.setattr(ci_image_dev, "stop_on_signals", Mock())
    monkeypatch.setattr(ci_image_dev, "dev_image", Mock())
    monkeypatch.setattr(ci_image, "provisioned_environment", MagicMock())
    monkeypatch.setattr(ci_image, "cache_dir", lambda: tmp_path)
    monkeypatch.setattr(ci_image, "tag", Mock())
    monkeypatch.setattr(ci_image_run.ci_cache, "evict", Mock())
    run = Mock(side_effect=[ruff, 0])
    monkeypatch.setattr(ci_image_run, "run", run)
    assert ci_image_run.main() == ruff
    commands = [call.args[1] for call in run.call_args_list]
    assert (
        commands
        == [
            ["bash", "scripts/ci/source/format.sh"],
            ["bash", "scripts/ci/web/web-contract.sh"],
        ][:runs]
    )


def test_the_launcher_refuses_an_argument_that_it_would_ignore():
    # Without this, naming a test here would run all of them.
    launcher = [
        "bash",
        ROOT / "scripts/ci/runner/ci-image.sh",
        "test",
        "tests/http_server",
    ]
    result = subprocess.run(launcher, capture_output=True, text=True)
    assert result.returncode == 2
    assert "unrecognized arguments: tests/http_server" in result.stderr


def test_a_command_sees_the_working_tree_without_a_network(
    tmp_path, monkeypatch
):
    call = Mock(return_value=3)
    monkeypatch.setattr(ci_image_run.subprocess, "call", call)
    monkeypatch.setattr(ci_image_dev, "TEMP_ROOT", tmp_path)
    status = ci_image_run.run("lint", ["ruff", "--version"], tmp_path, IMAGE)
    assert status == 3
    ((argv,), _) = call.call_args
    assert argv[-2:] == ["ruff", "--version"]
    assert argv[argv.index("--network") + 1] == "none"
    assert f"type=bind,src={ROOT},dst={ROOT}" in mounts(argv)
    assert f"type=bind,src={tmp_path},dst=/opt/ci-env,readonly" in mounts(argv)
    assert f"CI_VENV={ci_image.ENVIRONMENT}/lint" in argv
    assert not list(tmp_path.iterdir())


def test_a_linked_worktree_mounts_its_git_directory(tmp_path):
    def git(*command):
        subprocess.run(["git", "-C", tmp_path, *command], check=True)

    git("init", "--quiet", "main")
    identity = ("-c", "user.name=CI", "-c", "user.email=ci@example.test")
    commit = ("commit", "--quiet", "--allow-empty", "--message=fixture")
    git("-C", "main", *identity, *commit)
    git("-C", "main", "worktree", "add", "--quiet", "../linked")
    common = Path(tmp_path, "main/.git").resolve()
    assert mounts(ci_image.git_mounts(tmp_path.resolve() / "linked")) == {
        f"type=bind,src={common},dst={common},readonly"
    }
    assert ci_image.git_mounts(tmp_path.resolve() / "main") == []
