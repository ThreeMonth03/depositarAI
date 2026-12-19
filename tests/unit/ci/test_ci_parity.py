"""Exercise parity and admission against synthetic CI receipts."""

import shutil
from copy import deepcopy
from pathlib import Path

import pytest

from scripts.ci import ci_image_dev, ci_image_receipt, ci_parity
from scripts.ci.ci_job import MANIFEST

pytestmark = pytest.mark.unit


@pytest.fixture
def receipts(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    path = root / MANIFEST
    path.parent.mkdir(parents=True)
    fixture = Path(__file__).with_name("fixtures") / "ci-parity-jobs.toml"
    shutil.copyfile(fixture, path)
    git = ci_image_dev.git
    git(root, "init", "--quiet", "--template=")
    git(root, "add", str(MANIFEST))
    git(
        root,
        "-c",
        "user.name=CI fixture",
        "-c",
        "user.email=ci@example.test",
        "commit",
        "-qm",
        "Fixture manifest",
    )
    monkeypatch.setattr(ci_parity, "ROOT", root)
    head = git(root, "rev-parse", "HEAD")
    revision = ci_image_dev.clean_revision(root, head)
    # Prove the comparison uses the recorded commit's manifest.
    path.write_text("[jobs]\n")
    local = {
        **ci_image_dev.receipt(
            ci_image_dev.ROOT, revision, "push", "sha256:" + "b" * 64
        ),
        "result": "pass",
        "lanes": {
            "lint": {"result": "pass"},
            "web": {"result": "pass"},
            "docs": {"result": "pass"},
            "docker": {"result": "hosted"},
            "network-probe": {"result": "pass"},
        },
    }
    hosted = []
    for name in ("lint", "web"):
        report = deepcopy(local)
        del report["dirty"]  # Pre-parity receipts were clean at creation.
        report["image_digest"] = "sha256:" + "e" * 64
        report["lanes"] = {name: {"result": "pass"}}
        hosted.append(report)
    return local, hosted


def write_artifacts(tmp_path, local, hosted):
    ci_image_dev.write_receipt(tmp_path, local)
    directory = tmp_path / "hosted"
    for index, report in enumerate(hosted):
        artifact = directory / f"ci-receipt-{index}"
        artifact.mkdir(parents=True)
        ci_image_dev.write_receipt(artifact, report)
    return [str(tmp_path / "receipt.json"), "--hosted-dir", str(directory)]


def test_matching_receipts(receipts, tmp_path, capsys):
    args = write_artifacts(tmp_path, *receipts)
    assert ci_parity.main(args) == 0
    table = capsys.readouterr().out
    assert "Checks passed          match     2" in table
    assert "docker, sarif" in table
    assert "network-probe" not in table
    assert "mismatch" not in table


@pytest.mark.parametrize(
    ("side", "field", "value", "detail"),
    [
        ("hosted", "commit", "f" * 40, "Commit"),
        ("local", "tree", "f" * 40, "Local tree"),
        ("hosted", "tree", "f" * 40, "Hosted 1 tree"),
        ("local", "dirty", True, "dirty tree"),
        ("hosted", "image_tag", "depositarai-ci:" + "f" * 64, "Image key"),
        (
            "hosted",
            "environment_key",
            "-".join(["f" * 64] * 3),
            "Environment key",
        ),
        (
            "hosted",
            "lock_digests",
            {"dependencies/uv.lock": "f" * 64},
            "Lock digests",
        ),
    ],
)
def test_receipt_identity_mismatch(
    receipts, tmp_path, capsys, side, field, value, detail
):
    local, hosted = receipts
    report = local if side == "local" else hosted[0]
    report[field] = value
    assert ci_parity.main(write_artifacts(tmp_path, local, hosted)) == 1
    assert detail in capsys.readouterr().out


@pytest.mark.parametrize(
    ("side", "result", "detail"),
    [
        ("local", "missing", "local missing, hosted pass"),
        ("hosted", "missing", "local pass, hosted missing"),
        ("hosted", "skipped", "local pass, hosted skipped"),
        ("hosted", "fail", "local pass, hosted fail"),
        ("both", "skipped", "local skipped, hosted skipped"),
    ],
)
def test_required_check_mismatch(
    receipts, tmp_path, capsys, side, result, detail
):
    local, hosted = receipts
    reports = (
        [local, hosted[0]]
        if side == "both"
        else [local if side == "local" else hosted[0]]
    )
    for report in reports:
        if result == "missing":
            del report["lanes"]["lint"]
        else:
            report["lanes"]["lint"]["result"] = result
            report["result"] = "fail"
    assert ci_parity.main(write_artifacts(tmp_path, local, hosted)) == 1
    assert detail in capsys.readouterr().out


def test_matching_failures_demonstrate_parity(receipts, tmp_path, capsys):
    local, hosted = receipts
    for report in (local, hosted[0]):
        report["lanes"]["lint"]["result"] = "fail"
        report["result"] = "fail"
    assert ci_parity.main(write_artifacts(tmp_path, local, hosted)) == 0
    assert "local fail, hosted fail" in capsys.readouterr().out


def test_unmigrated_checks_compare_when_both_run(receipts, tmp_path, capsys):
    local, hosted = receipts
    hosted[0]["lanes"]["docs"] = {"result": "fail"}
    assert ci_parity.main(write_artifacts(tmp_path, local, hosted)) == 1
    assert "docs                   mismatch  local pass, hosted fail" in (
        capsys.readouterr().out
    )


def test_duplicate_hosted_check_is_ambiguous(receipts, tmp_path, capsys):
    local, hosted = receipts
    hosted[1]["lanes"].update(hosted[0]["lanes"])
    assert ci_parity.main(write_artifacts(tmp_path, local, hosted)) == 1
    assert "duplicate check IDs" in capsys.readouterr().out


def test_run_id_can_use_the_same_artifact_reader(
    receipts, tmp_path, monkeypatch
):
    local, _, directory = write_artifacts(tmp_path, *receipts)

    def download(run_id, destination):
        assert run_id == "1234"
        shutil.copytree(directory, destination, dirs_exist_ok=True)

    monkeypatch.setattr(ci_parity, "TEMP_ROOT", tmp_path)
    monkeypatch.setattr(ci_parity, "download_receipts", download)
    assert ci_parity.main([local, "--run-id", "1234"]) == 0


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"tree": "f" * 40}, "tree differs"),
        ({"dirty": True}, "dirty tree"),
        ({"lanes": {}}, "required check lint did not run"),
        (
            {"lanes": {"lint": {"result": "fail"}}},
            "required check lint failed",
        ),
    ],
)
def test_receipt_admission_rejects_invalid_evidence(
    receipts, tmp_path, changes, message
):
    local, _ = receipts
    tree = local["tree"]
    ci_image_dev.write_receipt(tmp_path, local)
    path = tmp_path / "receipt.json"
    ci_image_receipt.validate_receipt(
        ci_image_receipt.load_receipt(path), tree=tree, required={"lint"}
    )
    ci_image_dev.write_receipt(tmp_path, {**local, **changes})
    with pytest.raises(ValueError, match=message):
        ci_image_receipt.validate_receipt(
            ci_image_receipt.load_receipt(path), tree=tree, required={"lint"}
        )
