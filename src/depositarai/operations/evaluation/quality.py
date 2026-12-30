"""Check captured search replies against expected state and source metadata."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any, cast

from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import BundleError
from depositarai.quality import comparison, contract, evaluator
from depositarai.quality.capture import expected_manifest
from depositarai.serialization import strict_json

MAX_INPUT_BYTES = 8 * 1024 * 1024


def read_input(path: Path) -> object:
    with path.open("rb") as stream:
        raw = stream.read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        raise ValueError("input too large")
    return cast(object, strict_json(raw))


def _report(
    input_path: Path | None,
    candidate_path: Path | None,
    plan_path: Path | None,
    bundle_path: Path | None,
    manifest: str | None,
) -> dict[str, Any]:
    plan = (
        contract.validate_cases(read_input(plan_path))
        if plan_path is not None
        else None
    )
    if input_path is None:
        checked_plan = cast(dict[str, Any], plan)
        return {
            "schema_version": 1,
            "status": "plan_valid",
            "plan_sha256": contract.plan_digest(checked_plan),
            "case_count": len(checked_plan["cases"]),
            "turn_count": sum(
                len(case["turns"]) for case in checked_plan["cases"]
            ),
        }
    capture = read_input(input_path)
    if candidate_path is not None:
        report = comparison.compare(
            capture, read_input(candidate_path), cast(dict[str, Any], plan)
        )
        # The CLI report can be shared without exposing the review keys.
        for case in report["cases"]:
            for turn in case["turns"]:
                for name in ("baseline_first_loss", "candidate_first_loss"):
                    losses: dict[str, str] = turn[name]
                    turn[name] = {
                        sha256(key.encode()).hexdigest(): stage
                        for key, stage in losses.items()
                    }
        return report
    bundle = (
        CatalogBundle.load(
            bundle_path,
            expected_manifest_sha256=cast(str, manifest),
            retain_display=True,
        )
        if bundle_path is not None
        else None
    )
    return evaluator.evaluate(capture, plan, bundle=bundle)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input", type=Path, help="JSON capture of search replies"
    )
    parser.add_argument(
        "--compare", type=Path, help="compare this capture with --input"
    )
    parser.add_argument(
        "--plan", type=Path, help="JSON test cases and expected results"
    )
    parser.add_argument(
        "--bundle",
        type=Path,
        help="catalog bundle to check against the capture",
    )
    parser.add_argument(
        "--expected-manifest-sha256", help="SHA-256 of the bundle manifest"
    )
    parser.add_argument("--manifest", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    input_path: Path | None = args.input
    candidate_path: Path | None = args.compare
    plan_path: Path | None = args.plan
    bundle_path: Path | None = args.bundle
    manifest = expected_manifest(parser, args)
    if bool(bundle_path) != bool(manifest) or (bundle_path and not input_path):
        parser.error(
            "provide --bundle and --expected-manifest-sha256 with --input"
        )
    if input_path is None and plan_path is None:
        parser.error("provide --input or --plan")
    if candidate_path is not None and (
        input_path is None or plan_path is None or bundle_path is not None
    ):
        parser.error("--compare requires --input and --plan without --bundle")
    try:
        report = _report(
            input_path, candidate_path, plan_path, bundle_path, manifest
        )
    except evaluator.OtherCatalogError:
        error = "The capture names another catalog than --bundle."
        print(json.dumps({"status": "invalid_input", "error": error}))
        return 2
    except comparison.QuestionMismatchError as error:
        print(
            json.dumps(
                {
                    "status": "invalid_input",
                    "error": "question_set_mismatch",
                    **error.details,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 2
    except (
        BundleError,
        OSError,
        UnicodeError,
        ValueError,
        TypeError,
        KeyError,
        RecursionError,
    ):
        print(
            json.dumps(
                {"status": "invalid_input", "error": "quality_capture_invalid"}
            )
        )
        return 2
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    if report.get("verdict") == "loss":
        return 1
    return 0 if report["status"] in {"passed", "plan_valid", "compared"} else 1
