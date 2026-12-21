"""Exercise parity and admission against CI receipt fixtures."""

import json
import os
import shutil
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from scripts.ci import ci_image, ci_image_dev, ci_image_receipt, ci_parity
from scripts.ci.ci_invocation import read_invocation
from scripts.ci.ci_job import MANIFEST, manifest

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
            "python-coverage": {"result": "pass"},
            "docs": {"result": "pass"},
            "docker": {"result": "hosted"},
            "network-probe": {"result": "pass"},
        },
    }
    hosted = []
    for name in ("lint", "web", "python-coverage"):
        report = deepcopy(local)
        del report["dirty"]  # Pre-parity receipts were clean at creation.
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
    assert "python-coverage        match     local pass, hosted pass" in table
    assert "docker, sarif" in table
    assert "network-probe" not in table
    assert "mismatch" not in table


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("unpublished", {"Image digest"}),
        ("same-image", set()),
        ("different-image", {"Image digest"}),
        ("lane-outcome", {"lint"}),
    ],
)
def test_ready_lint_receipt_distinguishes_image_and_lane_divergence(
    change, expected
):
    # The local receipt and ready lint artifact are trimmed to their shared
    # lanes, with source IDs, digests and environment keys replaced.
    directory = JOBS_FIXTURE.parent
    local = ci_image_receipt.load_receipt(directory / "ready-lint-local.json")
    hosted = ci_image_receipt.load_receipt(
        directory / "ready-lint-hosted.json"
    )
    declared = manifest(ci_image.ROOT)
    jobs = {name: declared[name] for name in hosted["lanes"]}
    if change != "unpublished":
        local.update(
            image_digest_source="registry", image_digest=hosted["image_digest"]
        )
    if change == "different-image":
        local["image_digest"] = "sha256:" + "9" * 64
    if change == "lane-outcome":
        hosted["lanes"]["lint"]["result"] = "fail"

    rows = ci_parity.identity_rows(
        local, [hosted], local["tree"], at_merge=True
    )
    rows += ci_parity.check_rows(
        local, ci_parity.combine_checks([hosted]), jobs, strict=True
    )
    assert ci_parity.mismatch_names(rows) == expected


@pytest.mark.parametrize(
    ("side", "field", "value", "detail"),
    [
        ("hosted", "commit", "f" * 40, "Commit"),
        ("local", "tree", "f" * 40, "Local tree"),
        ("hosted", "tree", "f" * 40, "Hosted 1 tree"),
        ("local", "dirty", True, "dirty tree"),
        ("hosted", "image_tag", "depositarai-ci:" + "f" * 64, "Image key"),
        ("hosted", "image_digest", "sha256:" + "f" * 64, "Image digest"),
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


@pytest.fixture
def failure_tree(tmp_path):
    fixture = JOBS_FIXTURE.with_name("ci-parity-failure")
    root = tmp_path / "tree"
    shutil.copytree(fixture, root)
    scripts = ci_image.ROOT / "scripts/ci"
    shutil.copytree(
        scripts,
        root / "scripts/ci",
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("jobs.toml", "jscpd", "__pycache__"),
    )
    for path in (ci_image.DOCKERFILE, ci_image.DOCKERIGNORE, *ci_image.LOCKS):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ci_image.ROOT / path, root / path)
    git = ci_image_dev.git
    git(root, "init", "--quiet", "--template=")
    git(root, "add", "--all")
    git(
        root,
        "-c",
        "user.name=CI fixture",
        "-c",
        "user.email=ci@example.test",
        "commit",
        "-qm",
        "Fail a check",
    )
    return root


def run_fixture(root, args, **env):
    path = f"{Path(sys.executable).parent}:{os.environ['PATH']}"
    return subprocess.run(
        args,
        cwd=root,
        env={**os.environ, "PATH": path, **env},
        capture_output=True,
        text=True,
        timeout=20,
    )


def receipt_environment(local, folder, job, steps, workflow="ci"):
    return {
        "CI_IMAGE_DIGEST": local["image_digest"],
        "CI_COMPARISON_BASE": local["base"],
        "CI_ENVIRONMENT_KEY": local["environment_key"],
        "CI_INVOCATION_DIR": str(folder / "ci-invocations"),
        "CI_STEP_RESULTS": json.dumps(steps),
        "GITHUB_JOB": job,
        "GITHUB_SHA": local["commit"],
        "GITHUB_EVENT_NAME": local["event"],
        "GITHUB_WORKFLOW_REF": (
            f"example/fixture/.github/workflows/{workflow}.yml@refs/heads/main"
        ),
        "RUNNER_TEMP": str(folder),
    }


def write_hosted_fixture(root, folder, local, name, job):
    folder.mkdir(parents=True)
    step = run_fixture(
        root,
        ["bash", "scripts/ci/ci.sh", name],
        GITHUB_ACTIONS="true",
        RUNNER_TEMP=str(folder),
        CI_INVOCATION_DIR=str(folder / "ci-invocations"),
        CI_ENVIRONMENT_KEY=local["environment_key"],
    )
    assert step.returncode in {0, 1}, step.stderr
    steps = {name: {"outcome": "failure" if step.returncode else "success"}}
    receipt = run_fixture(
        root,
        [sys.executable, "-B", "-m", "scripts.ci.ci_image_receipt"],
        **receipt_environment(local, folder, job, steps),
    )
    assert receipt.returncode == 0, receipt.stderr
    return ci_image_receipt.load_receipt(folder / "ci-receipt/receipt.json")


@pytest.fixture
def write_receipt(failure_tree, tmp_path, monkeypatch):
    """Run the hosted receipt writer in process against the fixture tree."""
    root = failure_tree
    monkeypatch.setattr(ci_image_receipt, "ROOT", root)
    revision = ci_image_dev.clean_revision(
        root, ci_image_dev.git(root, "rev-parse", "HEAD")
    )
    local = ci_image_dev.receipt(
        root, revision, "pull_request", "sha256:" + "a" * 64
    )

    def write(workflow, steps):
        folder = tmp_path / workflow
        folder.mkdir()
        environment = receipt_environment(
            local, folder, "passing-check", steps, workflow
        )
        for key, value in environment.items():
            monkeypatch.setenv(key, value)
        ci_image_receipt.main()
        return ci_image_receipt.load_receipt(
            folder / "ci-receipt/receipt.json"
        )

    return write


UNAFFECTED = {"scope": {"outputs": {"run": "false"}}}


@pytest.mark.parametrize(
    ("workflow", "steps", "lanes", "result"),
    [
        (
            "ci",
            {"fixture-pass": {"outcome": "success"}},
            {"fixture-pass": "pass"},
            "pass",
        ),
        (
            "ci",
            {**UNAFFECTED, "fixture-pass": {"outcome": "skipped"}},
            {"fixture-pass": "skipped"},
            "fail",
        ),
        (
            "observability-offline",
            UNAFFECTED,
            {"fixture-chart": "skipped"},
            "pass",
        ),
        (
            "observability-offline",
            {"scope": {"outputs": {"run": "true"}}},
            {"fixture-chart": "skipped"},
            "fail",
        ),
        (
            "observability-offline",
            {**UNAFFECTED, "fixture-chart": {"outcome": "success"}},
            {"fixture-chart": "pass"},
            "fail",
        ),
    ],
)
def test_receipt_records_the_workflow_checks_and_scope_skip(
    write_receipt, workflow, steps, lanes, result
):
    # Both workflows have a passing-check job. Only the named workflow's
    # checks belong in its receipt.
    report = write_receipt(workflow, steps)
    assert report["workflow"] == workflow
    assert {
        name: lane["result"] for name, lane in report["lanes"].items()
    } == lanes
    assert all("invocation" not in lane for lane in report["lanes"].values())
    assert report["result"] == result
    scope_skipped = workflow == "observability-offline" and result == "pass"
    assert report.get("scope_skipped", False) is scope_skipped


def test_receipt_rejects_a_workflow_without_the_job(write_receipt):
    with pytest.raises(ValueError, match="no CI image checks for job"):
        write_receipt("docs", {"fixture-pass": {"outcome": "success"}})


@pytest.mark.parametrize("received", [True, False])
def test_negative_fixture_fails_parity(
    failure_tree, tmp_path, monkeypatch, capsys, received
):
    root = failure_tree
    monkeypatch.setattr(ci_parity, "ROOT", root)
    revision = ci_image_dev.clean_revision(
        root, ci_image_dev.git(root, "rev-parse", "HEAD")
    )
    local = ci_image_dev.receipt(root, revision, "push", "sha256:" + "a" * 64)
    directory = tmp_path / "hosted"
    for name, job, expected in (
        ("fixture-pass", "passing-check", 0),
        ("fixture-fail", "failing-check", 1),
    ):
        step = run_fixture(
            root,
            ["bash", "scripts/ci/ci.sh", "--local", name],
            CI_INVOCATION_DIR=str(tmp_path),
            CI_ENVIRONMENT_KEY=local["environment_key"],
        )
        assert step.returncode == expected, step.stderr
        result = "fail" if expected else "pass"
        local["lanes"][name] = {
            "result": result,
            **read_invocation(tmp_path, name),
        }
        folder = directory / job
        hosted = write_hosted_fixture(root, folder, local, name, job)
        assert hosted["result"] == result
        hosted_lane = hosted["lanes"][name]
        assert hosted_lane["result"] == result
        assert (
            hosted_lane["invocation"]["argv"][-1]
            == local["lanes"][name]["invocation"]["argv"][-1]
        )
        if expected and not received:
            shutil.rmtree(folder)
    ci_image_dev.write_receipt(tmp_path, local)
    assert (
        ci_parity.main(
            [str(tmp_path / "receipt.json"), "--hosted-dir", str(directory)]
        )
        == 1
    )
    table = capsys.readouterr().out
    result = "fail" if received else "missing"
    assert (
        f"fixture-fail           mismatch  local fail, hosted {result}"
        in table
    )
    assert "Checks passed          match     1" in table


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
        ("python-coverage", "push", "missing", 0),
        ("python-coverage", "push", "pass", 1),
        ("python-coverage", "pull_request", "missing", 1),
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
            lanes.pop("python-coverage", None)
            if "web" in lanes:
                lanes["web"]["result"] = "skipped"
    assert ci_parity.main(write_artifacts(tmp_path, local, hosted)) == expected
    table = capsys.readouterr().out
    assert f"local pass, hosted {result}" in table
    assert ("mismatch" in table) == bool(expected)


@pytest.mark.parametrize("changed", [False, True])
def test_legacy_hosted_events_require_the_same_workflow(changed):
    jobs = {
        "python-coverage": {
            "workflow": "ci",
            "job": "python-coverage",
            "step": "Test",
        }
    }

    def read_git(command, *args):
        if command == "show":
            return JOBS_FIXTURE.read_text(encoding="utf-8")
        assert args[-1] == ".github/workflows/ci.yml"
        return args[-1] if changed else ""

    ci_parity.legacy_hosted_events("legacy", jobs, read_git)
    assert ("hosted_events" in jobs["python-coverage"]) is not changed


def test_hosted_receipts_must_agree_on_event(receipts, tmp_path, capsys):
    local, hosted = receipts
    hosted[0]["event"] = "push"
    assert ci_parity.main(write_artifacts(tmp_path, local, hosted)) == 1
    assert "disagree on the workflow event" in capsys.readouterr().out


def test_hosted_receipts_must_come_from_one_workflow(
    receipts, tmp_path, capsys
):
    local, hosted = receipts
    hosted[0]["workflow"] = "observability-offline"
    assert ci_parity.main(write_artifacts(tmp_path, local, hosted)) == 1
    assert "disagree on the workflow\n" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("event", "result", "guard", "detail"),
    [
        ("pull_request", "pass", "job", None),
        ("pull_request", "fail", "job", "hosted-only check fail"),
        ("pull_request", "missing", "job", "hosted-only check missing"),
        ("pull_request", "skipped", "job", "hosted-only check skipped"),
        ("pull_request", "cancelled", "job", "hosted-only check cancelled"),
        ("push", "skipped", None, None),
        ("push", "missing", "job", None),
        ("push", "missing", None, "hosted-only check missing"),
        ("push", "pass", "job", "hosted-only check pass"),
    ],
)
def test_required_hosted_only_checks_must_pass_or_skip_as_declared(
    event, result, guard, detail
):
    jobs = {
        "core": {
            "workflow": "ci",
            "container": False,
            "environment": "ci-image",
        },
        "report": {
            "workflow": "ci",
            "container": False,
            "environment": "ci-image",
            "hosted": "GitHub artifacts",
            "hosted_events": ["pull_request"],
            "hosted_event_guard": guard,
        },
        # Container checks never run locally and are not compared.
        "image": {"workflow": "ci", "container": True},
    }
    lanes = {"core": {"result": "pass"}, "image": {"result": "fail"}}
    if result != "missing":
        lanes["report"] = {"result": result}
    hosted = ci_parity.combine_checks([{"event": event, "lanes": lanes}])
    local = {"lanes": {"core": {"result": "pass"}}}
    rows = ci_parity.check_rows(local, hosted, jobs)
    mismatches = [row for row in rows if row[1] == "mismatch"]
    assert mismatches == ([("report", "mismatch", detail)] if detail else [])
    assert rows[-1] == ("Hosted-only IDs", "listed", "image, report")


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

    def download(run_id, destination, attempt):
        assert run_id == "1234"
        assert attempt == 2
        shutil.copytree(directory, destination, dirs_exist_ok=True)

    monkeypatch.setattr(ci_parity, "TEMP_ROOT", tmp_path)
    monkeypatch.setattr(ci_parity, "download_receipts", download)
    assert ci_parity.main([local, "--run-id", "1234", "--attempt", "2"]) == 0


@pytest.mark.parametrize(
    ("attempt", "pattern"),
    [(None, "ci-receipt-*"), (3, "ci-receipt-*-attempt-3")],
)
def test_download_filters_for_the_selected_attempt(
    tmp_path, monkeypatch, attempt, pattern
):
    def run(command, **_options):
        assert command == [
            "gh",
            "run",
            "download",
            "1234",
            "--pattern",
            pattern,
            "--dir",
            str(tmp_path),
        ]

    monkeypatch.setattr(ci_parity.subprocess, "run", run)
    ci_parity.download_receipts("1234", tmp_path, attempt)


def test_attempt_requires_a_workflow_run(capsys):
    with pytest.raises(SystemExit, match="2"):
        ci_parity.main(
            ["local.json", "--hosted-dir", "hosted", "--attempt", "2"]
        )
    assert "--attempt requires --run-id" in capsys.readouterr().err


def test_load_receipt_handles_missing_path(tmp_path):
    with pytest.raises(ValueError, match="could not read receipt JSON"):
        ci_image_receipt.load_receipt(tmp_path / "receipt.json")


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
