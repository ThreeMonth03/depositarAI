"""Check how make test and make format run commands in the CI image."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from depositarai.operations.shared.paths import repository_root
from scripts.ci.runner import ci_image, ci_image_dev, ci_image_run, ci_job

ROOT = repository_root()
FIXTURES = Path(__file__).parent / "fixtures"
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
    command = ci_image_run.selected_command("test")
    assert command[command.index("loadgroup") + 1 :] == tests


@pytest.mark.parametrize(
    "name",
    [
        "tests/ci/runner/test_ci_image_graph.py",
        "tests/test_private_io.py::test_one_process_holds_a_directory",
    ],
)
def test_one_python_file_or_node_runs_serially(monkeypatch, name):
    monkeypatch.setenv("TESTS", name)
    command = ci_image_run.selected_command("test")
    assert command[command.index("-n") + 1] == "0"
    assert command[-1] == name


def test_the_help_example_selects_an_existing_test(monkeypatch, tmp_path):
    monkeypatch.setenv("MAKE_TEST_REPORT", str(tmp_path / "report"))
    output = subprocess.check_output(["make", "help"], text=True)
    example = output.split("make test TESTS=")[1].split()[0]
    monkeypatch.setenv("TESTS", example)
    assert ci_image_run.selected_command("test")[-1] == example[4:]
    path, line = example.split(":")
    assert "test(" in Path(path).read_text().splitlines()[int(line) - 1]


@pytest.mark.parametrize(
    ("tests", "names"),
    [
        ("web/tests", []),
        ("./web/tests/", []),
        ("./web/tests/search.spec.ts:80", ["tests/search.spec.ts:80"]),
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
    command = ci_image_run.selected_command("test")
    job = ci_job.manifest(ROOT)["website-browser"]
    assert command == [*job["command"].split(), *names]


@pytest.mark.parametrize(
    ("tests", "message"),
    [
        ("web/tests/search.spec.ts tests/http_server", "separately"),
        ("web/tests/nothing.spec.ts", "does not exist"),
        ("web/tests/gateway.spec.ts", "LANES=website-nginx"),
        ("./web//tests/gateway.spec.ts", "LANES=website-nginx"),
    ],
)
def test_make_test_refuses_specs_that_it_cannot_run(
    monkeypatch, tests, message
):
    monkeypatch.setenv("TESTS", tests)
    with pytest.raises(ValueError, match=message):
        ci_image_run.selected_command("test")


@pytest.mark.parametrize(
    ("skipped", "status"), [([], 0), (["needs nginx"], 1)]
)
def test_a_skipped_browser_test_fails_the_run(
    monkeypatch, tmp_path, skipped, status
):
    def browser(argv):
        report = {"failed": [], "skipped": skipped}
        Path(argv[-1]).write_text(json.dumps(report))
        return 0  # Playwright counts a skipped test as passed.

    monkeypatch.setattr(ci_image_dev, "TEMP_ROOT", tmp_path)
    monkeypatch.setattr(
        ci_image_dev,
        "container_command",
        lambda *_, extra_env, **__: [extra_env["MAKE_TEST_REPORT"]],
    )
    monkeypatch.setattr(ci_image_run.subprocess, "call", browser)
    command = ["bash", ci_image_run.WEB_SPEC]
    assert ci_image_run.run(command, tmp_path, IMAGE) == status


def test_browser_rerun_selects_only_the_failed_variant(
    monkeypatch, capsys, tmp_path
):
    monkeypatch.setattr(ci_image_dev, "TEMP_ROOT", tmp_path)
    monkeypatch.setattr(ci_image, "ROOT", tmp_path)
    monkeypatch.setattr(ci_image, "git_mounts", lambda _: [])
    monkeypatch.setattr(ci_image, "locked_packages", lambda *_: tmp_path)
    (tmp_path / "web").mkdir()
    (tmp_path / "web/tests").mkdir()
    (tmp_path / "web/tests/english-ui.spec.ts").touch()

    def browser(argv):
        variable = next(
            arg for arg in argv if arg.startswith("MAKE_TEST_REPORT=")
        )
        env = {**os.environ, "MAKE_TEST_REPORT": variable.split("=", 1)[1]}
        subprocess.run(
            ["node", FIXTURES / "failed_browser_run.ts"],
            cwd=ROOT / "web",
            env=env,
            check=True,
            capture_output=True,
        )
        return 1

    monkeypatch.setattr(ci_image_run.subprocess, "call", browser)
    assert (
        ci_image_run.run(["bash", ci_image_run.WEB_SPEC], tmp_path, IMAGE) == 1
    )
    retry, summary = capsys.readouterr().out.splitlines()
    assert summary == "Skipped: 1 (1 fixture disabled)"
    (tmp_path / "Makefile").write_text("test:\n\t@printenv TESTS\n")
    value = subprocess.check_output(
        ["bash", "-c", retry], cwd=tmp_path, text=True
    )
    monkeypatch.setenv("TESTS", value)
    command = ci_image_run.selected_command("test")
    assert command[-2:] == [
        "tests/english-ui.spec.ts:175",
        r"--grep=^(browser english-ui\.spec\.ts light \[a b\])$",
    ]


def test_pictures_are_copied_with_their_folders(tmp_path, monkeypatch):
    monkeypatch.setattr(ci_image, "ROOT", tmp_path)
    picture = tmp_path / "web/test-results/ui-preview/home.png"
    picture.parent.mkdir(parents=True)
    picture.write_bytes(b"picture")
    ci_image_run.copy_pictures(tmp_path / "shots")
    copy = tmp_path / "shots/ui-preview/home.png"
    assert copy.read_bytes() == b"picture"


@pytest.mark.parametrize(
    ("revision", "version", "success"),
    [
        ("123", "1.2.3.4", True),
        ("123", "1.2.3.4 ", True),
        ("456", "1.2.3.4", False),
        ("123", "1.2.3.5", False),
    ],
)
def test_browser_specs_use_the_build_playwright_expects(
    tmp_path, revision, version, success
):
    script = tmp_path / ci_image_run.WEB_SPEC
    script.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / ci_image_run.WEB_SPEC, script)
    browsers = tmp_path / "web/node_modules/playwright-core/browsers.json"
    browsers.parent.mkdir(parents=True)
    browsers.write_text(
        '{"browsers":[{"name":"chromium-headless-shell",'
        '"browserVersion":"1.2.3.4","revision":"123"}]}'
    )
    shell = (
        tmp_path
        / f"chromium_headless_shell-{revision}"
        / "chrome-headless-shell-linux64/chrome-headless-shell"
    )
    shell.parent.mkdir(parents=True)
    shell.write_text(f"#!/bin/sh\necho 'Chromium {version}'\n")
    shell.chmod(0o755)
    npm = tmp_path / "npm"
    npm.write_text('#!/bin/sh\necho "$1"\n')
    npm.chmod(0o755)
    done = subprocess.run(
        ["bash", script],
        cwd=tmp_path,
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "PLAYWRIGHT_BROWSERS_PATH": str(tmp_path),
        },
        capture_output=True,
        text=True,
    )
    assert (done.returncode == 0) is success, done.stderr
    assert ("test" in done.stdout) is success


def test_a_failed_browser_check_leaves_no_old_pictures(tmp_path):
    script = tmp_path / ci_image_run.WEB_SPEC
    script.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / ci_image_run.WEB_SPEC, script)
    old = tmp_path / "web/test-results/home.png"
    browsers = tmp_path / "web/node_modules/playwright-core/browsers.json"
    for path in (old, browsers):
        path.parent.mkdir(parents=True)
        path.write_text('{"browsers": []}')
    command = ("bash", ci_image_run.WEB_SPEC)
    done = subprocess.run(
        command, cwd=tmp_path, capture_output=True, text=True
    )
    assert done.returncode == 1
    assert "Playwright expects Chromium" in done.stderr
    assert not old.exists()


def test_new_files_are_formatted_before_git_knows_them(
    tmp_path, tmp_path_factory
):
    outside = tmp_path_factory.mktemp("outside")

    code = {"py": ("x = {  }\n", "x = {}\n"), "sh": ("a  b\n", "a b\n")}
    ci_image_dev.git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("ignored.*\n")
    names = ("tracked", "moved", "new", "ignored")
    files = [(name, kind) for name in names for kind in code]
    for name, kind in files:
        (tmp_path / f"{name}.{kind}").write_text(code[kind][0])
        if name in {"tracked", "moved"}:
            ci_image_dev.git(tmp_path, "add", f"{name}.{kind}")
    for kind in code:
        (tmp_path / f"moved.{kind}").unlink()
    # A link can lead to a file outside of the repository.
    for kind in code:
        (outside / f"linked.{kind}").write_text(code[kind][0])
        (tmp_path / f"link.{kind}").symlink_to(outside / f"linked.{kind}")
    program = ROOT / "scripts/ci/source/format.sh"
    subprocess.run(["bash", program], cwd=tmp_path, check=True)
    for name, kind in files:
        if name != "moved":
            text = (tmp_path / f"{name}.{kind}").read_text()
            assert text == code[kind][name != "ignored"], (name, kind)
    for kind in code:
        text = (outside / f"linked.{kind}").read_text()
        assert text == code[kind][0], kind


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
    monkeypatch, ruff, runs
):
    monkeypatch.setattr(ci_image_run.sys, "argv", ["ci_image_run", "format"])
    monkeypatch.setattr(ci_image_dev, "stop_on_signals", Mock())
    monkeypatch.setattr(ci_image_dev, "dev_image", Mock())
    monkeypatch.setattr(ci_image, "locked_packages", Mock())
    monkeypatch.setattr(ci_image, "tag", Mock())
    run = Mock(side_effect=[ruff, 0])
    monkeypatch.setattr(ci_image_run, "run", run)
    assert ci_image_run.main() == ruff
    commands = [call.args[0] for call in run.call_args_list]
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
    status = ci_image_run.run(["ruff", "--version"], tmp_path, IMAGE)
    assert status == 3
    ((argv,), _) = call.call_args
    assert argv[-2:] == ["ruff", "--version"]
    assert argv[argv.index("--network") + 1] == "none"
    assert f"type=bind,src={ROOT},dst={ROOT}" in mounts(argv)
    assert f"type=bind,src={tmp_path},dst=/opt/ci-env,readonly" in mounts(argv)
    assert not list(tmp_path.iterdir())


def test_a_linked_worktree_mounts_its_git_directory(tmp_path):
    ci_image_dev.git(tmp_path, "init", "--quiet", "main")
    commit = ("commit", "--quiet", "--allow-empty", "--message=fixture")
    ci_image_dev.git(tmp_path, "-C", "main", *commit)
    ci_image_dev.git(
        tmp_path, "-C", "main", "worktree", "add", "--quiet", "../linked"
    )
    common = Path(tmp_path, "main/.git").resolve()
    assert mounts(ci_image.git_mounts(tmp_path.resolve() / "linked")) == {
        f"type=bind,src={common},dst={common},readonly"
    }
    assert ci_image.git_mounts(tmp_path.resolve() / "main") == []
