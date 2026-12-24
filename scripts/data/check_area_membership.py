"""Compare catalog township memberships with the pinned full boundaries."""

import argparse
import json
from pathlib import Path

from depositarai.catalog import spatial


def _full_boundary_memberships(town_archive):
    from shapely import STRtree
    from shapely.geometry import shape

    from scripts.data.build_area_boundaries import boundary_rows

    rows = boundary_rows(town_archive, "TOWN_MOI_1120317")
    codes = [code for code, _ in rows]
    full = STRtree([geometry for _, (_, geometry) in rows])

    def intersecting_codes(geometry):
        return {
            codes[index]
            for index in full.query(shape(geometry), predicate="intersects")
        }

    return intersecting_codes


def compare_memberships(snapshot, town_archive):
    """Compare catalog geometry memberships and count budget fallbacks."""
    full_memberships = _full_boundary_memberships(town_archive)
    counts = {
        "geometries": 0,
        "full_memberships": 0,
        "lost": 0,
        "extra": 0,
        "budget_fallbacks": 0,
    }

    def count_fallback():
        counts["budget_fallbacks"] += 1

    with snapshot.open(encoding="utf-8") as packages:
        for line in packages:
            extent, _ = spatial.catalog_extent(
                json.loads(line), (), on_budget_fallback=count_fallback
            )
            if extent["provenance"] != "geometry":
                continue
            expected = full_memberships(extent["shape"])
            actual = set(extent["codes"])
            counts["geometries"] += 1
            counts["full_memberships"] += len(expected)
            counts["lost"] += len(expected - actual)
            counts["extra"] += len(actual - expected)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("town_archive", type=Path)
    parser.add_argument(
        "--geometries",
        type=int,
        default=700,
        help="valid geometries of the snapshot (default: %(default)s)",
    )
    args = parser.parse_args()
    counts = compare_memberships(args.snapshot, args.town_archive)
    print(json.dumps(counts))
    if counts["geometries"] != args.geometries:
        return f"Expected {args.geometries} geometries. See --geometries."
    if counts["lost"]:
        return "The simplified boundaries lose memberships."
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
