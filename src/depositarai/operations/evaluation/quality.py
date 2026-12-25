"""Check captured search replies against expected state and source metadata."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import BundleError
from depositarai.quality import contract, evaluator
from depositarai.quality.capture import expected_manifest
from depositarai.serialization import strict_json

MAX_INPUT_BYTES = 8 * 1024 * 1024


def read_input(path: Path) -> object:
    with path.open("rb") as stream:
        raw = stream.read(MAX_INPUT_BYTES + 1)
    if len(raw) > MAX_INPUT_BYTES:
        raise ValueError("input too large")
    return cast(object, strict_json(raw))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--expected-manifest-sha256")
    parser.add_argument("--manifest", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    input_path: Path | None = args.input
    plan_path: Path | None = args.plan
    bundle_path: Path | None = args.bundle
    manifest = expected_manifest(parser, args)
    if bool(bundle_path) != bool(manifest) or (bundle_path and not input_path):
        parser.error(
            "provide --bundle and --expected-manifest-sha256 with --input"
        )
    if input_path is None and plan_path is None:
        parser.error("provide --input or --plan")
    try:
        plan: dict[str, Any] | None = (
            contract.validate_cases(read_input(plan_path))
            if plan_path is not None
            else None
        )
        report: dict[str, Any]
        if input_path is None:
            checked_plan = cast(dict[str, Any], plan)
            report = {
                "schema_version": 1,
                "status": "plan_valid",
                "plan_sha256": contract.plan_digest(checked_plan),
                "case_count": len(checked_plan["cases"]),
                "turn_count": sum(
                    len(case["turns"]) for case in checked_plan["cases"]
                ),
            }
        else:
            bundle = (
                CatalogBundle.load(
                    bundle_path, expected_manifest_sha256=cast(str, manifest)
                )
                if bundle_path is not None
                else None
            )
            report = evaluator.evaluate(
                read_input(input_path), plan, bundle=bundle
            )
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
    return 0 if report["status"] in {"passed", "plan_valid"} else 1
