"""Exercise the profile selection, source exception, and pip hash check."""

import hashlib
import json
import os
import subprocess
import sys
import zipfile
from unittest import mock

import pytest
import tomllib

from scripts.ci.install import install_python_profile as installer


def test_incompatible_interpreter_fails_before_export(tmp_path, monkeypatch):
    def unexpected_uv():
        pytest.fail("ran uv before checking the selected interpreter")

    monkeypatch.setattr(installer, "pinned_uv", unexpected_uv)
    monkeypatch.setattr(
        installer, "python_info", lambda _: (tmp_path, "3.12.13")
    )
    prefix = tmp_path / "new"
    with pytest.raises(ValueError, match="api requires Python ==3.13"):
        installer.install("api", {"python": "==3.13"}, sys.executable, prefix)
    assert not prefix.exists()


def test_the_release_profile_contains_the_yaml_parser():
    project = tomllib.loads((installer.PROJECT / "pyproject.toml").read_text())
    [group] = json.loads(installer.PROFILES.read_text())["release"]["groups"]
    pins = project["dependency-groups"][group]
    assert any(pin.startswith("pyyaml==") for pin in pins)


def test_docs_installs_backend_and_isolates_the_source_exception(
    tmp_path, monkeypatch
):
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "setuptools==84.2.1\nmkdocs==1.6.1\njieba==0.42.1\n"
    )

    def export(uv, interpreter, groups, path):
        assert (uv, interpreter, groups) == ("uv", "python", ["build-backend"])
        path.write_text("setuptools==84.2.1\n")

    calls = []

    def install(interpreter, path, *options):
        assert interpreter == "python"
        calls.append((path.read_text(), options))

    monkeypatch.setattr(installer, "export", export)
    monkeypatch.setattr(installer, "pip_install", install)
    monkeypatch.delenv("PIP_CACHE_DIR", raising=False)
    paths = installer.docs_exports("uv", "python", requirements)
    installer.install_docs("python", "3.13.18", paths)
    assert calls == [
        ("setuptools==84.2.1\n", ()),
        ("mkdocs==1.6.1\n", ()),
        (
            "jieba==0.42.1\n",
            ("--no-binary=jieba", "--no-build-isolation", "--no-cache-dir"),
        ),
    ]


@pytest.mark.parametrize(
    ("python", "mode"),
    (
        ("/usr/bin/python3", ["--locked", "--python", "/usr/bin/python3"]),
        (None, ["--frozen"]),
    ),
)
def test_export_locks_an_interpreter_or_keeps_all_markers(
    tmp_path, monkeypatch, python, mode
):
    run = mock.Mock()
    monkeypatch.setattr(installer.subprocess, "run", run)
    path = tmp_path / "requirements.txt"
    installer.export("/tools/uv", python, ["api", "web"], path)
    command = ["/tools/uv", "export", "--offline", "--no-python-downloads"]
    command += ["--project", str(installer.PROJECT), "--quiet", "--no-header"]
    command += ["--no-annotate", *mode, "--only-group", "api"]
    command += ["--only-group", "web", "-o", str(path)]
    run.assert_called_once_with(command, check=True)


def test_install_export_preserves_already_matching_packages(
    tmp_path, monkeypatch
):
    requirements = str(tmp_path / "requirements.txt")
    monkeypatch.setattr(
        sys, "argv", [installer.__file__, "--install-export", requirements]
    )

    def run(command, *, check):
        assert check
        assert command[:4] == [sys.executable, "-I", "-B", "-m"]
        assert {"--require-hashes", "--only-binary=:all:", "--no-deps"} <= set(
            command
        )
        assert "--force-reinstall" not in command
        assert command[-3:] == ["--no-cache-dir", "-r", requirements]

    monkeypatch.setattr(installer.subprocess, "run", run)
    installer.main()


@pytest.fixture
def wheel_env(tmp_path, monkeypatch):
    prefix = tmp_path / "env"
    subprocess.run(
        [sys.executable, "-I", "-m", "venv", str(prefix)], check=True
    )
    monkeypatch.setenv("PIP_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    monkeypatch.setenv("PIP_FIND_LINKS", str(tmp_path))
    return str(prefix / "bin/python")


def wheel_requirements(path, version):
    wheel = path / f"profile_demo-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        info = f"profile_demo-{version}.dist-info"
        archive.writestr(
            f"{info}/METADATA",
            f"Metadata-Version: 2.1\nName: profile-demo\nVersion: {version}\n",
        )
        archive.writestr(
            f"{info}/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n"
        )
        archive.writestr(f"{info}/RECORD", "")
        archive.writestr("profile_demo.py", f"__version__ = {version!r}\n")
        if version == "1.0":
            archive.writestr("profile_demo_legacy.py", "")
    requirements = path / "requirements.txt"
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    requirements.write_text(
        f"profile-demo=={version} --hash=sha256:{digest}\n"
    )
    return requirements


def test_install_export_replaces_existing_wheel_code_and_metadata(
    tmp_path, wheel_env
):
    command = [wheel_env, "-I", "-B", installer.__file__, "--install-export"]
    for version in ("1.0", "2.0"):
        requirements = wheel_requirements(tmp_path, version)
        subprocess.run([*command, str(requirements)], check=True)

    probe = (
        "from importlib.metadata import distributions\n"
        "from importlib.util import find_spec\n"
        "import profile_demo\n"
        "print(profile_demo.__version__, find_spec('profile_demo_legacy'),\n"
        "      [d.version for d in distributions(name='profile-demo')])\n"
    )
    output = subprocess.check_output(
        [wheel_env, "-I", "-B", "-c", probe], text=True
    )
    assert output.strip() == "2.0 None ['2.0']"


def test_tampered_hash_refused_even_in_existing_prefix(tmp_path, wheel_env):
    requirements = wheel_requirements(tmp_path, "1.0")
    installer.pip_install(wheel_env, requirements)
    subprocess.run(
        [
            wheel_env,
            "-I",
            "-B",
            installer.__file__,
            "--verify",
            str(requirements),
        ],
        check=True,
    )

    requirements.write_text(f"profile-demo==1.0 --hash=sha256:{'0' * 64}\n")
    with pytest.raises(subprocess.CalledProcessError):
        installer.pip_install(wheel_env, requirements)


def test_inventory_detects_missing_pin(tmp_path):
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "profile-inventory-demo==1.0 ; python_version >= '3.9'\n"
    )
    with pytest.raises(ValueError, match="expected profile-inventory-demo"):
        installer.verify_inventory(requirements)
