"""Exercise parity and admission against synthetic CI receipts."""

import shutil
from copy import deepcopy
from pathlib import Path

import pytest

from scripts.ci import ci_image_dev, ci_image_receipt, ci_parity
from scripts.ci.ci_job import MANIFEST

pytestmark = pytest.mark.unit
JOBS_FIXTURE = Path(__file__).with_name("fixtures") / "ci-parity-jobs.toml"


@pytest.fixture
def receipts(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    path = root / MANIFEST
    path.parent.mkdir(parents=True)
    shutil.copyfile(JOBS_FIXTURE, path)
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
            ci_image_dev.ROOT, revision, "pull_request", "sha256:" + "b" * 64
        ),
        "result": "pass",
        "lanes": {
            "lint": {"result": "pass"},
            "web": {"result": "pass"},
            "coverage": {"result": "pass"},
            "docs": {"result": "pass"},
            "docker": {"result": "hosted"},
            "network-probe": {"result": "pass"},
        },
    }
    hosted = []
    for name in ("lint", "web", "coverage"):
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
    assert "Checks passed          match     3" in table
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


@pytest.mark.parametrize(
    ("name", "event", "result", "expected"),
    [
        ("web", "push", "skipped", 0),
        ("lint", "push", "skipped", 1),
        ("lint", "push", "missing", 1),
        ("web", "push", "pass", 1),
        ("web", "push", "missing", 1),
        ("web", "pull_request", "skipped", 1),
        ("web", None, "skipped", 1),
        ("coverage", "push", "missing", 0),
        ("coverage", "push", "pass", 1),
        ("coverage", "pull_request", "missing", 1),
    ],
)
def test_hosted_event_skip(
    receipts, tmp_path, capsys, name, event, result, expected
):
    local, hosted = receipts
    for report in hosted:
        report["event"] = event
        lanes = report["lanes"]
        if name in lanes:
            if result == "missing":
                del lanes[name]
            else:
                lanes[name]["result"] = result
        elif event == "push":
            lanes.pop("coverage", None)
            if "web" in lanes:
                lanes["web"]["result"] = "skipped"
    assert ci_parity.main(write_artifacts(tmp_path, local, hosted)) == expected
    table = capsys.readouterr().out
    assert f"local pass, hosted {result}" in table
    assert ("mismatch" in table) == bool(expected)


@pytest.mark.parametrize("changed", [False, True])
def test_legacy_hosted_events_require_the_same_workflow(changed):
    jobs = {"coverage": {"workflow": "ci", "job": "coverage", "step": "Test"}}

    def read_git(command, *args):
        if command == "show":
            return JOBS_FIXTURE.read_text(encoding="utf-8")
        assert args[-1] == ".github/workflows/ci.yml"
        return args[-1] if changed else ""

    ci_parity.legacy_hosted_events("legacy", jobs, read_git)
    assert ("hosted_events" in jobs["coverage"]) is not changed


def test_hosted_receipts_must_agree_on_event(receipts, tmp_path, capsys):
    local, hosted = receipts
    hosted[0]["event"] = "push"
    assert ci_parity.main(write_artifacts(tmp_path, local, hosted)) == 1
    assert "disagree on the workflow event" in capsys.readouterr().out


def test_unmigrated_checks_compare_when_both_run(receipts, tmp_path, capsys):
    local, hosted = receipts
    hosted[0]["lanes"]["docs"] = {"result": "fail"}
    assert ci_parity.main(write_artifacts(tmp_path, local, hosted)) == 1
    assert "docs                   mismatch  local pass, hosted fail" in (
        capsys.readouterr().out
    )


@pytest.mark.parametrize("scope_skipped", [True, False])
def test_independent_workflow_requires_its_checks_and_scope_evidence(
    scope_skipped,
):
    jobs = {
        "core": {
            "workflow": "ci",
            "container": False,
            "environment": "ci-image",
        },
        "chart": {
            "workflow": "observability-offline",
            "container": False,
            "environment": "ci-image",
            "scope": "observability-offline",
        },
    }
    local = {"lanes": {"chart": {"result": "skipped"}}}
    hosted = ci_parity.combine_checks(
        [
            {
                **local,
                "workflow": "observability-offline",
                "scope_skipped": scope_skipped,
            }
        ]
    )
    rows = ci_parity.check_rows(local, hosted, jobs)
    assert all(name != "core" for name, _, _ in rows)
    assert next(status for name, status, _ in rows if name == "chart") == (
        "match" if scope_skipped else "mismatch"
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
