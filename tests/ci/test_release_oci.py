"""Check the release scan contract with fixture OCI bytes and registry pins."""

import json
import os
import runpy
import subprocess
import sys
from datetime import UTC, datetime
from unittest.mock import patch

import pytest

from scripts.ci import container_inventory, release_oci

pytestmark = pytest.mark.unit
BINDING = {
    "source_sha": "a" * 40,
    "source_tree_sha": "b" * 40,
    "event": "workflow_dispatch",
    "ref": "refs/heads/main",
    "workflow_path": ".github/workflows/container-images.yml",
    "run_id": "1",
    "run_attempt": "2",
}


def write_blob(layout, data):
    raw = json.dumps(data).encode()
    digest = release_oci.sha256(raw)
    path = layout / "blobs/sha256" / digest[7:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return {"digest": digest, "size": len(raw)}


def write_image(layout, platform):
    config = write_blob(layout, platform)
    manifest = write_blob(layout, {"config": config, "layers": []})
    manifest["mediaType"] = release_oci.OCI_MANIFEST
    (layout / "index.json").write_text(json.dumps({"manifests": [manifest]}))
    return manifest["digest"], config["digest"]


@pytest.mark.parametrize("architecture", ["amd64", "arm64"])
def test_exported_image_reports_only_an_amd64_manifest(tmp_path, architecture):
    expected = write_image(
        tmp_path, {"os": "linux", "architecture": architecture}
    )
    if architecture == "amd64":
        assert release_oci.exported_image(tmp_path) == expected
    else:
        with pytest.raises(ValueError, match="linux/amd64"):
            release_oci.exported_image(tmp_path)


def test_manifest_blob_must_match_descriptor(tmp_path):
    manifest, _ = write_image(tmp_path, release_oci.AMD64)
    path = tmp_path / "blobs/sha256" / manifest[7:]
    raw = path.read_bytes()
    path.write_bytes(raw.replace(b'"layers"', b'"layerS"'))
    with pytest.raises(ValueError, match="digest mismatch"):
        release_oci.exported_image(tmp_path)
    path.write_bytes(raw + b" ")
    with pytest.raises(ValueError, match="size mismatch"):
        release_oci.exported_image(tmp_path)


def test_export_rejects_an_index_descriptor_and_malformed_digest(tmp_path):
    write_image(tmp_path, release_oci.AMD64)
    index = tmp_path / "index.json"
    document = json.loads(index.read_bytes())
    descriptor = document["manifests"][0]
    descriptor["digest"] = "malformed"
    index.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="Invalid image descriptor digest"):
        release_oci.exported_image(tmp_path)
    descriptor["mediaType"] = "application/vnd.oci.image.index.v1+json"
    index.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="without attestations"):
        release_oci.exported_image(tmp_path)


def test_pin_retries_and_scans_the_registry_child(monkeypatch):
    reference = "example.test/reviewed"
    digest = "sha256:" + "d" * 64
    raw = json.dumps(
        {
            "manifests": [
                {
                    "platform": release_oci.AMD64,
                    "mediaType": release_oci.OCI_MANIFEST,
                    "digest": digest,
                },
                {"platform": {"os": "unknown", "architecture": "unknown"}},
            ]
        }
    ).encode()
    pin = reference + "@" + release_oci.sha256(raw)
    history = []

    def docker(command, budget, *, stdout):
        history.append((command[-1], budget))
        if len(history) == 1:
            stdout.write(b"partial output")
            return 1, "unexpected HTTP status: 503"
        stdout.write(
            raw
            if command[-1] == pin
            else json.dumps(release_oci.AMD64).encode()
        )
        return 0, ""

    monkeypatch.setattr(release_oci.registry, "_docker", docker)
    with patch.object(release_oci.registry._Budget, "sleep") as sleep:
        assert release_oci.registry_manifest(pin) == reference + "@" + digest
    sleep.assert_called_once_with(5)
    assert [item[0] for item in history] == [
        pin,
        pin,
        reference + "@" + digest,
    ]
    assert all(budget is history[0][1] for _, budget in history)


def test_pin_inspection_stops_at_a_permanent_error_or_deadline(monkeypatch):
    registry = release_oci.registry
    pin = "example.test/reviewed@sha256:" + "d" * 64

    def docker(_command, budget, **_options):
        budget.remaining()
        return 1, "manifest unknown"

    monkeypatch.setattr(registry, "_docker", docker)
    with pytest.raises(subprocess.CalledProcessError):
        release_oci.registry_manifest(pin)
    monkeypatch.setattr(registry, "PULL_TIMEOUT", 0)
    with pytest.raises(TimeoutError, match=registry.TIMEOUT_ERROR):
        release_oci.registry_manifest(pin)


def test_source_binding_requires_the_actual_checkout(monkeypatch):
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    for key in ("EVENT_NAME", "REF", "RUN_ID", "RUN_ATTEMPT"):
        field = key.lower().removesuffix("_name")
        monkeypatch.setenv("GITHUB_" + key, BINDING[field])
    workflow = BINDING["workflow_path"] + "@" + BINDING["ref"]
    monkeypatch.setenv("GITHUB_WORKFLOW_REF", "owner/repo/" + workflow)
    git_ids = BINDING["source_sha"] + "\n" + BINDING["source_tree_sha"] + "\n"
    bake = release_oci.registry.BAKE.read_bytes()
    with patch.object(
        release_oci.subprocess,
        "check_output",
        side_effect=[git_ids, b"", bake],
    ):
        assert release_oci.source_binding() == BINDING | {
            "bake_sha256": release_oci.sha256(bake),
        }
    with pytest.raises(ValueError, match="does not match"):
        release_oci.source_binding()

    with (
        patch.object(
            release_oci.subprocess,
            "check_output",
            side_effect=[git_ids, b"", b""],
        ),
        pytest.raises(ValueError, match="differs from the source commit"),
    ):
        release_oci.source_binding()


def test_dirty_dockerfile_refuses_the_build(tmp_path, monkeypatch):
    root = release_oci.registry.BAKE.resolve().parents[2]
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text("FROM scratch\n")
    for args in (
        ["init", "-q"],
        ["add", "Dockerfile"],
        [
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.test",
            "commit",
            "-qm",
            "Track Dockerfile",
        ],
    ):
        subprocess.run(["git", *args], check=True, cwd=tmp_path, timeout=10)
    sha = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True, timeout=10
    ).strip()
    dockerfile.write_text("FROM scratch\nCOPY input /input\n")
    monkeypatch.setenv("GITHUB_SHA", sha)
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path / "runner"))
    monkeypatch.setenv("PYTHONPATH", str(root))
    result = subprocess.run(
        ["bash", str(root / "scripts/ci/build-scan-image.sh")],
        cwd=tmp_path,
        env={
            key: value
            for key, value in os.environ.items()
            if key != "IMAGE_NAME"
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 1
    assert "requires a clean tracked tree" in result.stderr


def test_scan_input_and_aggregate_require_matching_image_records(
    tmp_path, monkeypatch
):
    pin = "example.test/reviewed@sha256:" + "d" * 64
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    monkeypatch.setattr(release_oci, "source_binding", lambda: BINDING)
    monkeypatch.setattr(
        release_oci, "registry_manifest", lambda reference: reference
    )
    monkeypatch.setattr(
        container_inventory,
        "inventory",
        lambda: [{"name": "local"}, {"name": "remote", "pin": pin}],
    )
    manifest, _ = write_image(tmp_path / "oci", release_oci.AMD64)
    binding = tmp_path / "source-binding"
    binding.write_text(json.dumps(BINDING | {"source_tree_sha": "c" * 40}))
    with pytest.raises(ValueError, match="differs from the Bake source"):
        release_oci.scan_input(tmp_path, "local", "")
    binding.write_text(json.dumps(BINDING))
    assert (
        release_oci.scan_input(tmp_path, "local", "")
        == f"{tmp_path}/oci@{manifest}"
    )
    with pytest.raises(ValueError, match="image inventory"):
        release_oci.receipt(tmp_path)
    assert release_oci.scan_input(tmp_path, "remote", pin) == pin
    local = tmp_path / "local.json"
    local_time = json.loads(local.read_bytes())["scan_time"]
    remote_time = json.loads((tmp_path / "remote.json").read_bytes())[
        "scan_time"
    ]
    assert datetime.fromisoformat(local_time).tzinfo == UTC
    assert release_oci.artifact("local") == "release-oci-2-local"
    row = {
        "oci_artifact": "release-oci-2-local",
        "amd64_manifest": manifest,
        "scan_time": local_time,
    }
    assert release_oci.receipt(tmp_path) == {
        "schema_version": 1,
        **BINDING,
        "scan_time": max(local_time, remote_time),
        "images": {
            "local": row,
            "remote": {
                "pin": pin,
                "amd64_manifest": pin.split("@")[1],
                "scan_time": remote_time,
            },
        },
    }
    local.write_text(json.dumps(BINDING | row | {"run_attempt": "1"}))
    with pytest.raises(ValueError, match="another source"):
        release_oci.receipt(tmp_path)
    local.write_text(json.dumps(BINDING | row | {"oci_artifact": "other"}))
    with pytest.raises(ValueError, match="another image"):
        release_oci.receipt(tmp_path)


def test_cli_selects_outputs(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(release_oci, "scan_input", lambda *_: "fixture")
    monkeypatch.setattr(release_oci, "receipt", lambda *_: BINDING)
    _, config = write_image(tmp_path, release_oci.AMD64)
    release_oci.main(["config", str(tmp_path)])
    assert capsys.readouterr().out.strip() == config
    release_oci.main(["scan", str(tmp_path), "local", ""])
    assert capsys.readouterr().out.strip() == "fixture"
    release_oci.main(["receipt", str(tmp_path)])
    assert json.loads(capsys.readouterr().out) == BINDING
    with pytest.raises(ValueError, match="Unknown"):
        release_oci.main(["unknown", str(tmp_path)])


def test_cli_reports_validation_failure(tmp_path, monkeypatch):
    module = release_oci.__file__
    monkeypatch.setattr(sys, "argv", [module, "unknown", str(tmp_path)])
    with pytest.raises(SystemExit, match="Release image scan: Unknown"):
        runpy.run_path(module, run_name="__main__")
