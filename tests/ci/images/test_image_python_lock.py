"""Exercise the exact package gate with fixture image inventories."""

import json
import os
import subprocess
import sys
from collections import namedtuple
from datetime import UTC, datetime, timedelta
from importlib.metadata import distributions
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from scripts.ci.images import image_python_lock, python_inventory
from scripts.ci.images.image_python_lock import (
    compare,
    lock_pins,
    package_index,
)

IMAGE = "sha256:" + "a" * 64
installer = image_python_lock.install_python_profile


@pytest.fixture
def locked(tmp_path):
    export = tmp_path / "requirements.txt"
    export.write_text(
        "app-core==2.1 ; python_version == '3.13' \\\n"
        "    --hash=sha256:abcd\n"
        "app-core==1.9 ; python_version == '3.12'\n"
        "transport==5.0\n"
    )
    return lock_pins(export, {"python_version": "3.13"})


def test_matching_inventory(locked):
    installed = package_index([("App_Core", "2.1"), ("transport", "5.0")])
    matched = compare(installed, locked, {})
    assert matched.matches == locked
    assert matched.errors == []


@pytest.mark.parametrize(
    ("installed", "error"),
    (
        (
            {"app-core": "2.1", "transport": "5.0", "base-extra": "1.0"},
            "extra base-extra==1.0",
        ),
        (
            {"app-core": "2.2", "transport": "5.0"},
            "app-core==2.2 differs from lock pin 2.1",
        ),
        ({"app-core": "2.1"}, "missing transport==5.0"),
    ),
)
def test_mismatching_inventory(locked, installed, error):
    assert compare(installed, locked, {}).errors == [error]


def write_review(path, reviewed, image="reranker"):
    group = {
        "image": image,
        "owner": "ThreeMonth03",
        "reviewed": f"{reviewed}",
        "expires": f"{reviewed + timedelta(days=14)}",
        "reason": "The pinned base provides this distribution.",
        "packages": ["base-extra==1.0"],
    }
    path.write_text(json.dumps([group]))


def test_only_exact_reviewed_inherited_package_passes(tmp_path, locked):
    path = tmp_path / "allowlist.json"
    installed = {**locked, "base-extra": "1.0"}
    write_review(path, datetime.now(UTC).date())
    reviewed = image_python_lock.accepted_packages(path, "reranker")
    accepted = compare(installed, locked, reviewed)
    assert accepted.exceptions == {"base-extra": "1.0"}
    assert accepted.errors == []
    assert compare({**installed, "base-extra": "2.0"}, locked, reviewed).errors
    assert compare(locked, locked, reviewed).errors == [
        "unused exception base-extra==1.0"
    ]
    unreviewed = image_python_lock.accepted_packages(path, "web")
    assert compare(installed, locked, unreviewed).errors == [
        "extra base-extra==1.0"
    ]


def test_expired_or_misplaced_review_fails(tmp_path, monkeypatch):
    path = tmp_path / "allowlist.json"
    today = datetime.now(UTC).date()
    write_review(path, today - timedelta(days=15))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    assert image_python_lock.accepted_packages(path, "reranker") == {}
    write_review(path, today, image="gateway")
    with pytest.raises(ValueError, match="expected an image from"):
        image_python_lock.accepted_packages(path, "reranker")
    write_review(path, today)
    (group,) = json.loads(path.read_text())
    other = {**group, "packages": ["another==2.0"]}
    path.write_text(json.dumps([group, other]))
    with pytest.raises(ValueError, match="name each image once"):
        image_python_lock.accepted_packages(path, "reranker")


@pytest.mark.parametrize(
    "pins",
    (
        ["base-extra==*"],
        ["base-extra>=1.0"],
        ["base-extra==1.0", "base-extra==2.0"],
    ),
)
def test_inherited_package_review_requires_unique_exact_pins(pins):
    with pytest.raises(ValueError, match="exact|duplicate"):
        image_python_lock.pinned_packages(pins)


@pytest.mark.parametrize(
    ("pins", "message"),
    (
        ([], "review at least one exact distribution pin"),
        ("base-extra==1.0", "review at least one exact distribution pin"),
        (["base-extra==1.0", 1], "review pins must be name==version strings"),
    ),
)
def test_inherited_package_review_requires_a_list_of_strings(pins, message):
    with pytest.raises(ValueError, match=f"^{message}$"):
        image_python_lock.pinned_packages(pins)


@pytest.mark.parametrize(
    "row",
    (("", "1.0"), ("app core", "1.0"), ("app-core", ""), ("app-core", "1 b")),
)
def test_distribution_metadata_requires_a_name_and_fixed_version(row):
    message = "^invalid distribution metadata: {} {}$".format(*row)
    with pytest.raises(ValueError, match=message):
        image_python_lock.distribution_index([row])


@pytest.mark.parametrize(
    "line",
    (
        "app-core>=2.1",
        "app-core==2.1,<3",
        "app-core==2.*",
        "app-core @ https://example.invalid/app_core-2.1-py3-none-any.whl",
    ),
)
def test_lock_export_requires_exact_pins(tmp_path, line):
    export = tmp_path / "requirements.txt"
    export.write_text(f"transport==5.0\n{line}\n")
    with pytest.raises(ValueError, match="^expected an exact locked pin: app"):
        lock_pins(export, {"python_version": "3.13"})


def test_lock_packages_evaluates_the_frozen_export_per_image(monkeypatch):
    exports = []

    def export(uv, groups, path):
        # A frozen export keeps every marker for the image to evaluate.
        assert (uv, groups) == ("/tools/uv", ["api", "web"])
        exports.append(path)
        path.write_text("app-core==2.1 ; python_version == '3.13'\n")

    monkeypatch.setattr(installer, "pinned_uv", lambda: "/tools/uv")
    monkeypatch.setattr(installer, "export", export)
    lock = image_python_lock.lock_packages
    groups = ("api", "web")
    assert lock(groups, {"python_version": "3.13"}) == {"app-core": "2.1"}
    assert not exports[0].exists()
    with pytest.raises(ValueError, match="^no applicable lock pins for api, "):
        lock(groups, {"python_version": "3.12"})
    assert len(exports) == 2

    monkeypatch.setattr(installer, "pinned_uv", lambda: pytest.fail("ran uv"))
    assert lock((), {}) == {}


def test_review_cannot_allow_version_drift(locked):
    installed = {**locked, "app-core": "1.0"}
    result = compare(installed, locked, {"app-core": "1.0"})
    assert result.exceptions == {}
    assert "app-core==1.0 differs from lock pin 2.1" in result.errors


def test_duplicate_distributions_cannot_hide_a_different_version():
    with pytest.raises(ValueError, match="duplicate .*: app-core"):
        package_index([("app_core", "2.1"), ("App-Core", "1.9")])


def test_read_only_inventory_uses_image_entrypoint(monkeypatch):
    expected = {"environment": {}, "packages": [["app-core", "2.1"]]}

    def run(command, *, input, **options):
        assert command[:2] == ["docker", "run"]
        assert "--read-only" in command
        assert "--network=none" in command
        assert "--pull=never" in command
        assert command[-5:] == [
            "/opt/conda/bin/python",
            "sha256:fixture",
            "-I",
            "-B",
            "-",
        ]
        assert input == Path(python_inventory.__file__).read_text()
        assert options["check"]
        return subprocess.CompletedProcess(command, 0, json.dumps(expected))

    monkeypatch.setattr(image_python_lock.subprocess, "run", run)
    assert (
        image_python_lock.read_image("sha256:fixture", "/opt/conda/bin/python")
        == expected
    )


def test_inventory_only_counts_metadata_on_the_interpreters_path(tmp_path):
    prefix = tmp_path / "service"
    subprocess.run(
        [sys.executable, "-I", "-m", "venv", "--without-pip", str(prefix)],
        check=True,
    )
    python = str(prefix / "bin/python")
    service_site = Path(
        subprocess.check_output(
            [
                python,
                "-I",
                "-c",
                "import site; print(site.getsitepackages()[0])",
            ],
            text=True,
        ).strip()
    )
    system_site = tmp_path / "system-site"
    for site, version in ((service_site, "2.0"), (system_site, "1.0")):
        info = site / f"image_demo-{version}.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: image-demo\nVersion: {version}\n"
        )
    command = [python, "-I", "-B", python_inventory.__file__]
    isolated = json.loads(subprocess.check_output(command, text=True))
    assert package_index(isolated["packages"]) == {"image-demo": "2.0"}
    assert (system_site / "image_demo-1.0.dist-info/METADATA").is_file()

    # A licence counts only if the file is there and has text.
    (service_site / "image_demo.py").touch()
    licence = service_site / "image_demo-2.0.dist-info/LICENSE"
    record = f"image_demo.py,,\n{licence.relative_to(service_site)},,\n"
    licence.with_name("RECORD").write_text(record)
    for text, without in (
        (None, ["image-demo"]),
        ("\n", ["image-demo"]),
        ("MIT", []),
    ):
        if text:
            licence.write_text(text)
        found = json.loads(subprocess.check_output(command))
        assert found["without_licence"] == without

    (service_site / "base.pth").write_text(f"{system_site}\n")
    shared = json.loads(subprocess.check_output(command, text=True))
    with pytest.raises(ValueError, match="duplicate .*: image-demo"):
        package_index(shared["packages"])


def test_a_licence_can_stand_outside_the_package(tmp_path, monkeypatch):
    monkeypatch.setattr(python_inventory, "ADDED", tmp_path / "licenses")
    info = tmp_path / "demo_package-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Name: Demo_Package\n")
    (demo,) = distributions(path=[str(tmp_path)])
    record = info / "RECORD"
    # A package that only names others needs no text, one with a module does.
    record.write_text(f"{info.name}/METADATA,,\n")
    assert python_inventory.has_licence(demo)
    (tmp_path / "demo.py").touch()
    record.write_text(f"{info.name}/METADATA,,\ndemo.py,,\n")
    assert not python_inventory.has_licence(demo)
    text = tmp_path / "licenses/demo-package/LICENSE"
    text.mkdir(parents=True)
    assert not python_inventory.has_licence(demo)
    text.rmdir()
    text.symlink_to(info / "METADATA")
    assert not python_inventory.has_licence(demo)
    text.unlink()
    for content, found in ((b" \n", False), (b"\0MIT", False), (b"MIT", True)):
        text.write_bytes(content)
        assert python_inventory.has_licence(demo) == found


@pytest.mark.parametrize(
    ("name", "found"),
    [
        ("LICENSE", True),
        ("license.md", True),
        ("Licence", True),
        ("COPYING.txt", True),
        ("unlicensed.py", False),
    ],
)
def test_a_licence_file_has_a_usual_name(tmp_path, monkeypatch, name, found):
    monkeypatch.setattr(python_inventory, "ADDED", tmp_path / "licenses")
    info = tmp_path / "demo-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Name: demo\n")
    (info / "RECORD").write_text(f"{name},,\n")
    (tmp_path / name).write_text("MIT")
    (demo,) = distributions(path=[str(tmp_path)])
    assert python_inventory.has_licence(demo) == found


@pytest.mark.parametrize(
    ("fields", "names"),
    (
        ("License-Expression: MIT AND Zlib\nLicense: x", ["MIT", "Zlib"]),
        (
            "Classifier: License :: OSI Approved :: MIT License\n"
            "Classifier: Topic :: Text\nLicense: see the file",
            ["MIT License"],
        ),
        ("License: MPL-2.0 AND MIT", ["MPL-2.0", "MIT"]),
        ("", [""]),
    ),
)
def test_a_licence_name_can_stand_in_three_places(tmp_path, fields, names):
    info = tmp_path / "demo-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Name: demo\n{fields}\n")
    (demo,) = distributions(path=[str(tmp_path)])
    assert python_inventory.licence_names(demo) == names


def test_our_programs_may_load_their_packages():
    """Check the packages that are installed here. CI checks each image."""
    environment = python_inventory.python_inventory()
    licences = environment["licences"]
    for name in ("django", "pydantic", "httpx", "certifi", "redis"):
        assert {*licences[name]} <= image_python_lock.LICENCES


def test_inventory_reports_the_marker_environment_and_distributions():
    from pip._vendor.packaging.markers import default_environment

    inventory = python_inventory.python_inventory()
    assert inventory["environment"] == default_environment()
    assert ("pytest", pytest.__version__) in inventory["packages"]


def test_inventory_formats_prerelease_implementations(monkeypatch):
    version = namedtuple("Version", "major minor micro releaselevel serial")
    release = version(3, 14, 2, "candidate", 1)
    target = SimpleNamespace(
        implementation=SimpleNamespace(name="cpython", version=release),
        platform="linux",
        version_info=release,
    )
    monkeypatch.setattr(python_inventory, "sys", target)
    environment = python_inventory.python_inventory()["environment"]
    assert environment["implementation_version"] == "3.14.2c1"
    assert environment["python_version"] == "3.14"


@pytest.mark.parametrize(
    ("packages", "matches", "errors"),
    (
        (
            [["App_Core", "2.1"], ["transport", "5.0"], ["base-extra", "1.0"]],
            {"app-core": "2.1", "transport": "5.0"},
            [],
        ),
        (
            [["app_core", "2.1"], ["App-Core", "1.9"], ["transport", "4.0"]],
            {"app-core": "2.1"},
            [
                "duplicate distribution metadata: app-core (2.1, 1.9)",
                "transport==4.0 differs from lock pin 5.0",
                "unused exception base-extra==1.0",
            ],
        ),
    ),
)
def test_verify_prints_the_image_comparison(capsys, packages, matches, errors):
    environment = {"python_version": "3.13"}
    image = {
        "environment": environment,
        "packages": packages,
        "licences": {"app-core": ["MIT"], "base-extra": ["Unknown"]},
        "without_licence": [],
    }
    locked = {"app-core": "2.1", "transport": "5.0"}
    fakes = {
        "read_image": mock.Mock(return_value=image),
        "lock_packages": mock.Mock(return_value=locked),
        "accepted_packages": mock.Mock(return_value={"base-extra": "1.0"}),
    }
    with mock.patch.multiple(image_python_lock, **fakes):
        assert image_python_lock.verify("reranker", IMAGE) == (not errors)
    fakes["read_image"].assert_called_once_with(IMAGE, "/opt/conda/bin/python")
    fakes["lock_packages"].assert_called_once_with(("reranker",), environment)
    allowlist = image_python_lock.ALLOWLIST
    fakes["accepted_packages"].assert_called_once_with(allowlist, "reranker")
    exceptions = {} if errors else {"base-extra": "1.0"}
    assert json.loads(capsys.readouterr().out) == {
        "image": "reranker",
        "reference": IMAGE,
        "packages": sorted(packages),
        "matches": matches,
        "accepted": exceptions,
        "without_licence": [],
        "errors": errors,
    }


@pytest.mark.parametrize("image", ["conversation-api", "web", "reranker"])
def test_a_package_without_a_licence_that_fits_fails(capsys, image):
    observed = {
        "environment": {},
        "packages": [
            ["pattern", "1.0"],
            ["transport", "5.0"],
            ["utility", "1.0"],
        ],
        "licences": {
            "pattern": ["Apache-2.0", "CNRI-Python"],
            "transport": ["MIT", "GPL-2.0-only"],
            "utility": [""],
        },
        "without_licence": ["transport", "utility"],
    }
    with mock.patch.multiple(
        image_python_lock,
        read_image=mock.Mock(return_value=observed),
        lock_packages=mock.Mock(
            return_value={"pattern": "1.0", "transport": "5.0"}
        ),
        accepted_packages=mock.Mock(return_value={}),
    ):
        assert not image_python_lock.verify(image, IMAGE)
    question = "check whether we may load pattern: Apache-2.0, CNRI-Python"
    assert json.loads(capsys.readouterr().out)["errors"] == [
        "extra utility==1.0",
        "no licence text of transport",
        "no licence text of utility",
        *([] if image == "reranker" else [question]),
        "check whether we may load transport: MIT, GPL-2.0-only",
    ]


def test_allowlist_changes_select_the_python_images():
    from scripts.ci.images import container_inventory, container_scope

    images = container_scope.required_images(
        container_inventory.inventory(), {str(image_python_lock.ALLOWLIST)}
    )
    assert {row["name"] for row in images} == image_python_lock.PROFILES.keys()


@pytest.fixture
def scan_env(monkeypatch, tmp_path):
    """Isolate the scan job environment, verification and subprocesses."""
    fakes = SimpleNamespace(
        verify=mock.Mock(return_value=True), run=mock.Mock(), tools=tmp_path
    )
    monkeypatch.setattr(image_python_lock, "verify", fakes.verify)
    monkeypatch.setattr(image_python_lock.subprocess, "run", fakes.run)
    monkeypatch.delenv("IMAGE_PIN", raising=False)
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin")
    return fakes


def test_scan_skips_images_without_a_python_profile(scan_env, monkeypatch):
    monkeypatch.setenv("IMAGE_NAME", "web-nginx")
    monkeypatch.delenv("RUNNER_TEMP")
    assert image_python_lock.scan()
    scan_env.verify.assert_not_called()


def test_scan_verifies_a_pinned_image_without_building(scan_env, monkeypatch):
    pin = "registry.invalid/web@" + IMAGE
    monkeypatch.setenv("IMAGE_NAME", "web")
    monkeypatch.setenv("IMAGE_PIN", pin)
    scan_env.verify.return_value = False
    assert not image_python_lock.scan()
    scan_env.verify.assert_called_once_with("web", pin)
    scan_env.run.assert_not_called()


@pytest.mark.parametrize(
    ("name", "installs_uv"), (("web", True), ("opensearch-search", False))
)
def test_scan_verifies_the_built_image_id(
    scan_env, monkeypatch, name, installs_uv
):
    tools = scan_env.tools
    (tools / "image.id").write_text(IMAGE + "\n")
    monkeypatch.setenv("IMAGE_NAME", name)
    assert image_python_lock.scan()
    scan_env.verify.assert_called_once_with(name, IMAGE)
    installer = "scripts/ci/install/install-tool.sh"
    command = ["bash", installer, "uv", str(tools)]
    installs = [mock.call(command, check=True)] if installs_uv else []
    assert scan_env.run.mock_calls == installs
    prefix = str(tools) + os.pathsep if installs_uv else ""
    assert os.environ["PATH"] == prefix + "/usr/bin"


def test_scan_rejects_a_malformed_image_id(scan_env, monkeypatch):
    (scan_env.tools / "image.id").write_text("web:latest\n")
    monkeypatch.setenv("IMAGE_NAME", "web")
    with pytest.raises(ValueError, match="^web: expected a built image ID$"):
        image_python_lock.scan()
    scan_env.verify.assert_not_called()
    scan_env.run.assert_not_called()
