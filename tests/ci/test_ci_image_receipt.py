"""Exercise CI receipt admission and the hosted receipt writer."""

import json
import shutil

import pytest

from scripts.ci import ci_image, ci_image_dev, ci_image_receipt
from scripts.ci.ci_job import MANIFEST

pytestmark = pytest.mark.unit
# Both workflows have a passing-check job.
JOBS = """
[jobs.fixture-pass]
workflow = "ci"
job = "passing-check"
container = false
environment = "ci-image"

[jobs.fixture-chart]
workflow = "observability-offline"
job = "passing-check"
container = false
environment = "ci-image"
scope = "observability-offline"
"""
UNAFFECTED = {"scope": {"outputs": {"run": "false"}}}


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "tree"
    shutil.copytree(
        ci_image.ROOT / "scripts/ci",
        root / "scripts/ci",
        ignore=shutil.ignore_patterns("jscpd", "__pycache__"),
    )
    (root / MANIFEST).write_text(JOBS)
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
        "Fixture checks",
    )
    return root


@pytest.fixture
def local(checkout):
    revision = ci_image_dev.clean_revision(
        checkout, ci_image_dev.git(checkout, "rev-parse", "HEAD")
    )
    return ci_image_dev.receipt(
        checkout, revision, "pull_request", "sha256:" + "a" * 64
    )


@pytest.fixture
def write_receipt(checkout, local, tmp_path, monkeypatch):
    """Run the hosted receipt writer in process against the fixture tree."""
    monkeypatch.setattr(ci_image_receipt, "ROOT", checkout)

    def write(workflow, steps):
        folder = tmp_path / workflow
        folder.mkdir()
        environment = {
            "CI_IMAGE_DIGEST": local["image_digest"],
            "CI_COMPARISON_BASE": local["base"],
            "CI_ENVIRONMENT_KEY": local["environment_key"],
            "CI_INVOCATION_DIR": str(folder / "ci-invocations"),
            "CI_STEP_RESULTS": json.dumps(steps),
            "GITHUB_JOB": "passing-check",
            "GITHUB_SHA": local["commit"],
            "GITHUB_EVENT_NAME": local["event"],
            "GITHUB_WORKFLOW_REF": (
                f"example/fixture/.github/workflows/{workflow}.yml"
                "@refs/heads/main"
            ),
            "RUNNER_TEMP": str(folder),
        }
        for key, value in environment.items():
            monkeypatch.setenv(key, value)
        ci_image_receipt.main()
        return ci_image_receipt.load_receipt(
            folder / "ci-receipt/receipt.json"
        )

    return write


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
    # Only the named workflow's checks belong in its receipt.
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
    local, tmp_path, changes, message
):
    local.update(result="pass", lanes={"lint": {"result": "pass"}})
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
