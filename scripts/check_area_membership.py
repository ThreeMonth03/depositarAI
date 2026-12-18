"""Compare catalog township memberships with the pinned full boundaries."""

import argparse
import json
from pathlib import Path

from search.catalog import spatial


def compare_memberships(snapshot, town_archive):
    """Count valid geometries and changed dataset-township pairs offline."""
    from shapely import STRtree
    from shapely.geometry import shape

    from scripts.build_area_boundaries import boundary_rows

    rows = boundary_rows(town_archive, "TOWN_MOI_1120317")
    codes = [code for code, _ in rows]
    full = STRtree([geometry for _, (_, geometry) in rows])
    counts = {"geometries": 0, "full_memberships": 0, "lost": 0, "extra": 0}
    with snapshot.open(encoding="utf-8") as packages:
        for line in packages:
            geometry = spatial.publisher_shape(json.loads(line).get("spatial"))
            if geometry is None:
                continue
            expected = {
                codes[index]
                for index in full.query(
                    shape(geometry), predicate="intersects"
                )
            }
            actual = set(spatial.intersecting_townships(geometry))
            counts["geometries"] += 1
            counts["full_memberships"] += len(expected)
            counts["lost"] += len(expected - actual)
            counts["extra"] += len(actual - expected)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("town_archive", type=Path)
    args = parser.parse_args()
    counts = compare_memberships(args.snapshot, args.town_archive)
    print(json.dumps(counts))
    return int(not counts["geometries"] or counts["lost"] != 0)


if __name__ == "__main__":
    raise SystemExit(main())
