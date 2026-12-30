"""Install an exported list of packages, and refuse another hash."""

import hashlib
import os
import subprocess
import sys
import zipfile
from unittest import mock

import pytest

from scripts.ci.install import install_python_profile as installer


def test_export_keeps_all_markers(tmp_path, monkeypatch):
    run = mock.Mock()
    monkeypatch.setattr(installer.subprocess, "run", run)
    path = tmp_path / "requirements.txt"
    installer.export("/tools/uv", ["api", "web"], path)
    command = ["/tools/uv", "export", "--offline", "--no-python-downloads"]
    command += ["--project", str(installer.PROJECT), "--quiet", "--no-header"]
    command += ["--no-annotate", "--frozen", "--only-group", "api"]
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

    invoked = mock.Mock(side_effect=run)
    monkeypatch.setattr(installer.subprocess, "run", invoked)
    installer.main()
    invoked.assert_called_once()


@pytest.mark.parametrize(
    "args",
    [
        ["--install-export"],
        ["--install-export", "requirements", "extra"],
        ["--install", "requirements"],
    ],
)
def test_an_invalid_invocation_never_installs(monkeypatch, args):
    run = mock.Mock()
    monkeypatch.setattr(installer.subprocess, "run", run)
    monkeypatch.setattr(sys, "argv", [installer.__file__, *args])
    with pytest.raises(SystemExit, match="--install-export"):
        installer.main()
    run.assert_not_called()


def test_an_absent_uv_names_the_installation_command(monkeypatch):
    monkeypatch.setattr(installer.shutil, "which", lambda _: None)
    with pytest.raises(ValueError, match="install-tool.sh uv DIRECTORY"):
        installer.pinned_uv()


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


def test_another_hash_is_refused(tmp_path, wheel_env):
    requirements = wheel_requirements(tmp_path, "1.0")
    requirements.write_text(f"profile-demo==1.0 --hash=sha256:{'0' * 64}\n")
    command = [wheel_env, "-I", "-B", installer.__file__, "--install-export"]
    result = subprocess.run(
        [*command, str(requirements)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode
    assert "DO NOT MATCH THE HASHES" in result.stderr
