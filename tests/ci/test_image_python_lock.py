"""Exercise the exact package gate with fixture image inventories."""

import json
import os
import subprocess
import sys
from collections import namedtuple
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from scripts.ci import ci_image_inventory, image_python_lock
from scripts.ci.image_python_lock import compare, lock_pins, package_index

pytestmark = pytest.mark.integration

IMAGE = "sha256:" + "a" * 64
OBSERVABILITY = [image_python_lock.OBSERVABILITY]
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


def write_registry(
    path,
    date,
    *,
    name="python-image-lock",
    kind="temporary risk acceptance",
    image="reranker",
):
    path.write_text(
        "\n".join(
            (
                "[[source]]",
                f'name = "{name}"',
                f'kind = "{kind}"',
                "issue = 913",
                f"[source.reviews.{image}]",
                'packages = ["base-extra==1.0"]',
                'owner = "ThreeMonth03"',
                'reason = "The pinned base provides this distribution."',
                f'reviewed = "{date}"',
                f'expires = "{date + timedelta(days=14)}"',
            )
        )
    )


def test_only_exact_registered_inherited_package_passes(tmp_path, locked):
    path = tmp_path / "registry.toml"
    installed = {**locked, "base-extra": "1.0"}
    write_registry(path, datetime.now(UTC).date())
    reviewed = image_python_lock.registered_packages(path, "reranker")
    accepted = compare(installed, locked, reviewed)
    assert accepted.exceptions == {"base-extra": "1.0"}
    assert accepted.errors == []
    assert compare({**installed, "base-extra": "2.0"}, locked, reviewed).errors
    assert compare(locked, locked, reviewed).errors == [
        "unused exception base-extra==1.0"
    ]
    unreviewed = image_python_lock.registered_packages(path, "web")
    assert compare(installed, locked, unreviewed).errors == [
        "extra base-extra==1.0"
    ]


def test_expired_inherited_package_review_fails(tmp_path):
    path = tmp_path / "registry.toml"
    write_registry(path, datetime.now(UTC).date() - timedelta(days=15))
    with pytest.raises(ValueError, match="expired acceptance"):
        image_python_lock.registered_packages(path, "reranker")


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


def test_registry_without_python_image_reviews_accepts_nothing(tmp_path):
    path = tmp_path / "registry.toml"
    write_registry(path, datetime.now(UTC).date(), name="other-source")
    assert image_python_lock.registered_packages(path, "reranker") == {}


@pytest.mark.parametrize(
    ("options", "message"),
    (
        (
            {"kind": "permanent exception"},
            "python-image-lock: expected temporary risk acceptance",
        ),
        ({"image": "gateway"}, "python-image-lock: unknown image gateway"),
    ),
)
def test_registry_rejects_invalid_python_image_reviews(
    tmp_path, options, message
):
    path = tmp_path / "registry.toml"
    write_registry(path, datetime.now(UTC).date(), **options)
    image = options.get("image", "reranker")
    with pytest.raises(ValueError, match=f"^{message}$"):
        image_python_lock.registered_packages(path, image)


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

    def export(uv, python, groups, path):
        # A frozen export keeps every marker for the image to evaluate.
        assert (uv, python, groups) == ("/tools/uv", None, ["api", "web"])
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
        assert command[-6:] == [
            "/opt/conda/bin/python",
            "sha256:fixture",
            "-I",
            "-B",
            "-",
            "--python",
        ]
        assert input == Path(ci_image_inventory.__file__).read_text()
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
    command = [python, "-I", "-B", ci_image_inventory.__file__, "--python"]
    isolated = json.loads(subprocess.check_output(command, text=True))
    assert package_index(isolated["packages"]) == {"image-demo": "2.0"}
    assert (system_site / "image_demo-1.0.dist-info/METADATA").is_file()

    (service_site / "base.pth").write_text(f"{system_site}\n")
    shared = json.loads(subprocess.check_output(command, text=True))
    with pytest.raises(ValueError, match="duplicate .*: image-demo"):
        package_index(shared["packages"])


def test_inventory_reports_the_marker_environment_and_distributions():
    from pip._vendor.packaging.markers import default_environment

    inventory = ci_image_inventory.python_inventory()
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
    monkeypatch.setattr(ci_image_inventory, "sys", target)
    environment = ci_image_inventory.python_inventory()["environment"]
    assert environment["implementation_version"] == "3.14.2c1"
    assert environment["python_version"] == "3.14"


def test_inventory_python_mode_prints_without_writing(
    monkeypatch, tmp_path, capsys
):
    inventory = {"environment": {}, "packages": [["demo", "1.0"]]}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["ci_image_inventory.py", "--python"])
    monkeypatch.setattr(
        ci_image_inventory, "python_inventory", lambda: inventory
    )
    ci_image_inventory.main()
    assert json.loads(capsys.readouterr().out) == inventory
    assert not (tmp_path / "inventory.json").exists()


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
    image = {"environment": environment, "packages": packages}
    locked = {"app-core": "2.1", "transport": "5.0"}
    fakes = {
        "read_image": mock.Mock(return_value=image),
        "lock_packages": mock.Mock(return_value=locked),
        "registered_packages": mock.Mock(return_value={"base-extra": "1.0"}),
    }
    with mock.patch.multiple(image_python_lock, **fakes):
        assert image_python_lock.verify("reranker", IMAGE) == (not errors)
    fakes["read_image"].assert_called_once_with(IMAGE, "/opt/conda/bin/python")
    fakes["lock_packages"].assert_called_once_with(("reranker",), environment)
    registry = image_python_lock.REGISTRY
    fakes["registered_packages"].assert_called_once_with(registry, "reranker")
    exceptions = {} if errors else {"base-extra": "1.0"}
    assert json.loads(capsys.readouterr().out) == {
        "image": "reranker",
        "reference": IMAGE,
        "packages": sorted(packages),
        "matches": matches,
        "registered_exceptions": exceptions,
        "errors": errors,
    }


@pytest.mark.parametrize(
    "field", ("containerimage.config.digest", "containerimage.digest")
)
def test_selected_bake_targets_verify_built_image_ids(monkeypatch, field):
    targets = ["conversation-api", "web"]
    images = {name: "sha256:" + str(i) * 64 for i, name in enumerate(targets)}

    def run(command, *, check, env):
        assert command[:3] == ["docker", "buildx", "bake"]
        assert "--load" in command
        assert command[-2:] == targets
        assert set(json.loads(env["RECIPE_IDENTITIES"])) == set(targets)
        assert check
        metadata = Path(command[command.index("--metadata-file") + 1])
        metadata.write_text(
            json.dumps(
                {name: {field: image} for name, image in images.items()}
            )
        )

    observed = []

    def verify(name, image):
        observed.append((name, image))
        return name == "web"

    monkeypatch.setattr(image_python_lock.subprocess, "run", run)
    monkeypatch.setattr(image_python_lock, "verify", verify)
    assert not image_python_lock.bake(targets)
    assert observed == list(images.items())


def fake_bake(monkeypatch, records):
    """Record the Bake command, extra Bake targets and verified images."""
    calls = {"verified": []}

    def run(command, *, check, env):
        assert check
        metadata = Path(command[command.index("--metadata-file") + 1])
        extra = metadata.parent / "observability.json"
        added = extra.exists() and json.loads(extra.read_text())["target"]
        calls.update(scratch=metadata.parent, command=command)
        calls["extra"] = sorted(added or {})
        calls["labelled"] = set(json.loads(env["RECIPE_IDENTITIES"]))
        metadata.write_text(json.dumps(records))

    def verify(name, image):
        calls["verified"].append((name, image))
        return True

    monkeypatch.setattr(image_python_lock.subprocess, "run", run)
    monkeypatch.setattr(image_python_lock, "verify", verify)
    return calls


@pytest.mark.parametrize(
    ("targets", "requested", "extra"),
    (
        ([], ["python-lock", *OBSERVABILITY], OBSERVABILITY),
        (OBSERVABILITY, OBSERVABILITY, OBSERVABILITY),
        (["reranker"], ["reranker"], []),
    ),
)
def test_bake_requests_targets_and_the_observability_file(
    monkeypatch, targets, requested, extra
):
    selected = targets or sorted(image_python_lock.PROFILES)
    images = {name: "sha256:" + str(i) * 64 for i, name in enumerate(selected)}
    field = "containerimage.config.digest"
    calls = fake_bake(monkeypatch, {k: {field: v} for k, v in images.items()})
    assert image_python_lock.bake(targets)
    scratch = calls["scratch"]
    files = ["--file", str(image_python_lock.BAKE)]
    files += ["--file", str(scratch / "observability.json")] if extra else []
    metadata = ["--metadata-file", str(scratch / "metadata.json")]
    command = ["docker", "buildx", "bake", *files, "--load", *metadata]
    assert calls["command"] == [*command, *requested]
    assert calls["extra"] == extra
    assert calls["labelled"] == set(selected) - set(extra)
    assert calls["verified"] == list(images.items())
    assert not scratch.exists()


def test_bake_prefers_the_config_id_over_the_index_digest(monkeypatch):
    config, index = "sha256:" + "c" * 64, "sha256:" + "d" * 64
    both = {"containerimage.config.digest": config}
    both["containerimage.digest"] = index
    records = {"web": both, "reranker": {"containerimage.digest": index}}
    calls = fake_bake(monkeypatch, records)
    assert image_python_lock.bake(["web", "reranker"])
    assert calls["verified"] == [("web", config), ("reranker", index)]


@pytest.mark.parametrize(
    "record",
    (
        {},
        {"containerimage.digest": "sha256:abc"},
        {"containerimage.config.digest": "registry.invalid/web:tag"},
    ),
)
def test_bake_rejects_a_missing_or_malformed_image_id(monkeypatch, record):
    calls = fake_bake(monkeypatch, {"web": record})
    with pytest.raises(ValueError, match="^web: expected a built image ID"):
        image_python_lock.bake(["web"])
    assert calls["verified"] == []


def test_observability_bake_uses_the_chart_pin(tmp_path):
    from scripts.ci import container_inventory

    name = image_python_lock.OBSERVABILITY
    image = next(
        row
        for row in container_inventory.auxiliary_pins()
        if row["name"] == name
    )
    definition = image_python_lock.observability_bake(tmp_path)
    target = json.loads(definition.read_text())["target"][name]
    assert target["dockerfile-inline"] == f"FROM {image['pin']}\n"
    assert target["platforms"] == [image["platform"]]


def test_registry_changes_select_the_python_images():
    from scripts.ci import container_inventory, container_scope

    images = container_scope.required_images(
        container_inventory.inventory(), {str(image_python_lock.REGISTRY)}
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
    command = ["bash", "scripts/ci/install-uv.sh", str(tools)]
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


@pytest.mark.parametrize(
    ("argv", "mode", "args", "passed"),
    (
        (["scan"], "scan", (), False),
        (["bake"], "bake", ([],), True),
        (["bake", "web", "reranker"], "bake", (["web", "reranker"],), False),
        (["verify", "web", IMAGE], "verify", ("web", IMAGE), True),
    ),
)
def test_main_dispatches_each_mode(monkeypatch, argv, mode, args, passed):
    handler = mock.Mock(return_value=passed)
    monkeypatch.setattr(image_python_lock, mode, handler)
    monkeypatch.setattr(sys, "argv", ["image_python_lock.py", *argv])
    assert image_python_lock.main() == int(not passed)
    handler.assert_called_once_with(*args)


def test_main_rejects_an_unknown_bake_target(monkeypatch, capsys):
    bake = mock.Mock()
    monkeypatch.setattr(image_python_lock, "bake", bake)
    argv = ["image_python_lock.py", "bake", "web", "web-nginx"]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as raised:
        image_python_lock.main()
    assert raised.value.code == 2
    assert "error: choose a Python image target" in capsys.readouterr().err
    bake.assert_not_called()
