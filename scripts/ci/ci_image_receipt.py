"""Validate the receipts that local CI runs write."""

import json
import re
from collections.abc import Iterable
from typing import TextIO

from scripts.ci.ci_image import IMAGE_ID
from scripts.ci.ci_job import COUNT_FIELDS, TEST_RUNNERS

RAN = {"pass", "fail"}
LANE_OUTCOMES = ("pass", "fail", "skipped", "hosted")
GIT_OID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
SHA256 = re.compile(r"[a-f0-9]{64}")
IMAGE_TAG = re.compile(r"depositarai-ci:[a-f0-9]{64}")
ENVIRONMENT_KEY = re.compile(r"[a-f0-9]{64}(?:-[a-f0-9]{64}){2}")
IDENTITY_FIELDS = {
    "commit": GIT_OID,
    "tree": GIT_OID,
    "base": GIT_OID,
    "image_tag": IMAGE_TAG,
    "image_digest": IMAGE_ID,
    "environment_key": ENVIRONMENT_KEY,
}


def read_receipt(stream: TextIO) -> dict:
    try:
        report = json.load(stream)
    except (OSError, ValueError) as error:
        raise ValueError("could not read receipt JSON") from error
    if not isinstance(report, dict):
        raise ValueError("receipt must be a JSON object")
    for field, pattern in IDENTITY_FIELDS.items():
        value = report.get(field)
        if (
            field == "image_digest"
            and value is None
            and report.get("image_digest_source") == "unpublished"
        ):
            continue
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise ValueError(f"invalid receipt field {field}")
    locks = report.get("lock_digests")
    if (
        not isinstance(locks, dict)
        or not locks
        or not all(
            isinstance(value, str) and SHA256.fullmatch(value)
            for value in locks.values()
        )
    ):
        raise ValueError("invalid receipt lock digests")
    lanes = report.get("lanes")
    if not isinstance(lanes, dict) or not all(
        isinstance(lane, dict) and lane.get("result") in LANE_OUTCOMES
        for lane in lanes.values()
    ):
        raise ValueError("invalid receipt check outcomes")
    if report.get("result") not in ("pass", "fail"):
        raise ValueError("invalid receipt result")
    return report


def outcome(report: dict, name: str) -> str:
    return report["lanes"].get(name, {}).get("result", "missing")


def valid_runner_counts(counts: object) -> bool:
    return (
        isinstance(counts, dict)
        and counts.keys() == set(COUNT_FIELDS)
        and all(type(count) is int and count >= 0 for count in counts.values())
    )


def validate_lane_counts(name: str, result: str, counts: object) -> None:
    if (
        result not in RAN
        or not isinstance(counts, dict)
        or not all(
            runner in TEST_RUNNERS and valid_runner_counts(values)
            for runner, values in counts.items()
        )
    ):
        raise ValueError(f"invalid test counts for {name}")
    if result == "pass" and (
        not counts
        or any(
            not values["selected"]
            or values["selected"] != values["executed"] + values["skipped"]
            for values in counts.values()
        )
    ):
        raise ValueError(f"incomplete test counts for {name}")


def validate_test_counts(lanes: dict, local_jobs: dict | None) -> None:
    for name, lane in lanes.items():
        if "test_counts" in lane:
            validate_lane_counts(name, lane["result"], lane["test_counts"])
        if local_jobs is None or lane["result"] != "pass":
            continue
        job = local_jobs.get(name, {})
        suites = job.get("local", job).get("suites", job.get("suites", []))
        runners = {suite.split("/", 1)[0] for suite in suites}
        if lane.get("test_counts", {}).keys() != runners:
            raise ValueError(
                f"test counts differ from the manifest for {name}"
            )


def validate_receipt(
    report: dict,
    *,
    tree: str,
    required: Iterable[str] = (),
    local_jobs: dict | None = None,
) -> None:
    """Require a clean source tree and a pass for the requested checks.

    Older receipts came from clean-only producers.
    """
    if report.get("partial", False) is not False:
        raise ValueError("partial receipt cannot prove a full run")
    if report.get("dirty", False) is not False:
        raise ValueError("receipt records a dirty tree")
    if report["tree"] != tree:
        raise ValueError("receipt tree differs from the expected tree")
    validate_test_counts(report["lanes"], local_jobs)
    for name in sorted(required):
        result = outcome(report, name)
        if result not in RAN:
            raise ValueError(f"required check {name} did not run ({result})")
        if result == "fail":
            raise ValueError(f"required check {name} failed")
    if report["result"] != "pass" or any(
        lane["result"] == "fail" for lane in report["lanes"].values()
    ):
        raise ValueError("receipt contains a failed result")
