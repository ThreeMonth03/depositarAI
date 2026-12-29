"""Public CKAN records and pages for catalog and refresh tests."""

from functools import partial


def keyset_page(records, after_id, size):
    items = [row for row in records if row["id"] > (after_id or "")]
    return {"count": len(items), "results": items[:size]}


def public_record(number, **changes):
    return {
        "id": f"00000000-0000-4000-8000-{number:012d}",
        "name": f"dataset-{number}",
        "title": f"Dataset {number}",
        "private": False,
        "state": "active",
        "type": "dataset",
        **changes,
    }


def dataset(number=1, **changes):
    return {**public_record(number), "resources": [], **changes}


sync_dataset = partial(dataset, notes="Public dataset metadata")
