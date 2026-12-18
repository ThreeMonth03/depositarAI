"""Exercise the profile selection, source exception, and pip hash check."""

import hashlib
import os
import subprocess
import sys
import zipfile

import pytest

from scripts.ci import install_python_profile as installer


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


def test_tampered_hash_refused_even_in_existing_prefix(tmp_path, monkeypatch):
    prefix = tmp_path / "env"
    subprocess.run(
        [sys.executable, "-I", "-m", "venv", str(prefix)], check=True
    )
    python = str(prefix / "bin/python")
    wheel = tmp_path / "profile_demo-1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        info = "profile_demo-1.0.dist-info"
        archive.writestr(
            f"{info}/METADATA",
            "Metadata-Version: 2.1\nName: profile-demo\nVersion: 1.0\n",
        )
        archive.writestr(
            f"{info}/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n"
        )
        archive.writestr(f"{info}/RECORD", "")
    monkeypatch.setenv("PIP_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    monkeypatch.setenv("PIP_FIND_LINKS", str(tmp_path))
    requirements = tmp_path / "requirements.txt"
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    requirements.write_text(f"profile-demo==1.0 --hash=sha256:{digest}\n")
    installer.pip_install(python, requirements)
    subprocess.run(
        [
            python,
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
        installer.pip_install(python, requirements)


def test_inventory_detects_missing_pin(tmp_path):
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "profile-inventory-demo==1.0 ; python_version >= '3.9'\n"
    )
    with pytest.raises(ValueError, match="expected profile-inventory-demo"):
        installer.verify_inventory(requirements)
