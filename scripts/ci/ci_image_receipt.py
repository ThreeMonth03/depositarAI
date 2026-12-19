"""Write a hosted receipt for the CI image checks in this job."""

import json
import os
from pathlib import Path

from scripts.ci.ci_image import IMAGE_ID, ROOT
from scripts.ci.ci_image_dev import clean_revision, receipt, write_receipt
from scripts.ci.ci_job import manifest

OUTCOMES = {
    "success": "pass",
    "failure": "fail",
    "skipped": "skipped",
    "cancelled": "cancelled",
}


def job_results(jobs: dict, job_name: str, steps: dict) -> dict:
    results = {
        name: {
            "result": OUTCOMES[steps.get(name, {}).get("outcome", "skipped")]
        }
        for name, job in jobs.items()
        if job.get("job") == job_name and job.get("environment") == "ci-image"
    }
    if not results:
        raise ValueError(f"no CI image checks for job {job_name!r}")
    return results


def job_passed(jobs: dict, lanes: dict, event: str) -> bool:
    for name, lane in lanes.items():
        pr_only = jobs[name].get("scope") == "pull_request"
        expected = "skipped" if pr_only and event != "pull_request" else "pass"
        if lane["result"] != expected:
            return False
    return True


def main() -> None:
    digest = os.environ["CI_IMAGE_DIGEST"]
    if not IMAGE_ID.fullmatch(digest):
        raise ValueError("CI receipt requires an image SHA-256 digest")
    revision = clean_revision(ROOT, os.environ.get("CI_COMPARISON_BASE", ""))
    if revision["commit"] != os.environ["GITHUB_SHA"]:
        raise ValueError(
            "CI receipt source does not match the workflow commit"
        )
    report = receipt(ROOT, revision, os.environ["GITHUB_EVENT_NAME"], digest)
    if report["environment_key"] != os.environ["CI_ENVIRONMENT_KEY"]:
        raise ValueError("CI receipt environment does not match preparation")
    jobs = manifest(ROOT)
    report["lanes"] = job_results(
        jobs,
        os.environ["GITHUB_JOB"],
        json.loads(os.environ["CI_STEP_RESULTS"]),
    )
    if job_passed(jobs, report["lanes"], report["event"]):
        report["result"] = "pass"
    directory = Path(os.environ["RUNNER_TEMP"]) / "ci-receipt"
    directory.mkdir(exist_ok=True)
    write_receipt(directory, report)


if __name__ == "__main__":
    main()
