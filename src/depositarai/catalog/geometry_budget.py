"""Report publisher geometry complexity in a private catalog snapshot."""

import argparse
import json
import math
import sys

from depositarai.catalog import geometry, geometry_limits, spatial
from depositarai.catalog.build.policy import BundleError
from depositarai.catalog.build.snapshot import load_source


def _distribution(counts: list[int], budget: int):
    counts.sort()
    maximum = counts[-1] if counts else 0
    return {
        "max": maximum,
        "top_10": counts[-10:][::-1],
        "p99": counts[math.ceil(len(counts) * 0.99) - 1] if counts else None,
        "budget": budget,
        "headroom": budget / maximum if maximum else None,
    }


def check_geometry_budget(snapshot: str, *, uncapped: bool = False):
    """Report work through the first rejected charge, or full uncapped work."""
    limits = (
        geometry_limits.MAX_GEOMETRY_PARTS,
        geometry_limits.MAX_POLYGON_HOLES,
        geometry_limits.MAX_GEOMETRY_POSITIONS,
    )
    maxima = (0, 0, 0)
    budget = geometry.GEOMETRY_WORK_BUDGET
    structural_over_budget = work_over_budget = unmeasurable = 0
    weighted_counts = []
    for package in load_source(snapshot):
        raw = package.get("spatial")
        if raw is None or raw == "":
            continue
        counts = geometry.publisher_complexity(raw)
        if counts is None:
            unmeasurable += 1
            continue
        maxima = tuple(map(max, zip(maxima, counts, strict=True)))
        if any(
            count > limit for count, limit in zip(counts, limits, strict=True)
        ):
            structural_over_budget += 1
            continue
        units, _ = spatial.publisher_work(raw, uncapped=uncapped)
        weighted_counts.append(units)
        work_over_budget += units > budget
    return {
        "max_parts": maxima[0],
        "max_holes": maxima[1],
        "max_positions": maxima[2],
        "weighted_work": _distribution(weighted_counts, budget),
        "over_budget": structural_over_budget + work_over_budget,
        "work_over_budget": work_over_budget,
        "unmeasurable": unmeasurable,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", help="private JSONL or JSONL.gz snapshot")
    parser.add_argument(
        "--uncapped",
        action="store_true",
        help="measure full work distributions within structural limits",
    )
    args = parser.parse_args()
    try:
        report = check_geometry_budget(args.snapshot, uncapped=args.uncapped)
    except (BundleError, OSError) as error:
        print(f"Cannot read catalog snapshot: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report))
    return int(report["over_budget"] > 0)


if __name__ == "__main__":
    raise SystemExit(main())
