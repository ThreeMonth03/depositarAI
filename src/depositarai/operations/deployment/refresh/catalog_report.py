"""Show how complete the descriptions in the saved catalog are."""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from http.client import HTTPException
from pathlib import Path
from subprocess import SubprocessError
from typing import TYPE_CHECKING, Any

from .file_problems import READ_ERRORS, active_catalog, failed, settings

if TYPE_CHECKING:
    from depositarai.conditions.completeness import Item

# The ten entries of the page of a dataset, in the order of the page.
_ENTRIES = {
    "notes": "Description",
    "tags": "Keywords",
    "time": "Period",
    "place": "Place",
    "language": "Language",
    "data_type": "Data type",
    "process": "Method",
    "publisher": "Organization or author",
    "licence": "Licence",
    "formats": "File format",
}
_STATES = {
    "stated": "Given",
    "read": "Found by the site",
    "missing": "Missing",
    "unreadable": "Unreadable",
}


def checked_catalog(config: Mapping[str, Any]):
    """Load the catalog, and check the datasets that visitors may see."""
    # Catalog readers bind the site when imported, after settings are read.
    from depositarai.catalog.bundle import CatalogBundle
    from depositarai.conditions.completeness import completeness

    from . import visibility

    # Reading it can take a minute. A refresh may start in the meantime.
    with active_catalog(config) as (_, active, _):
        catalog = active
    bundle = CatalogBundle.load(
        catalog["bundle_path"],
        expected_manifest_sha256=catalog["manifest"],
        verify_membership=False,
        retain_display=True,
    )
    if bundle.bundle_id != catalog["bundle_id"]:
        raise ValueError
    checks = {
        key: completeness(
            document, bundle.condition_metadata[key], bundle.display[key]
        )
        for key, document in bundle.by_id.items()
    }
    # A withdrawal during the load or scoring must still take effect.
    withdrawn = visibility.run(config, visibility.LIST)["datasets"]
    for key in withdrawn:
        checks.pop(key, None)
    if not checks:
        raise ValueError
    return bundle, checks


def _print_dataset(identifier: str, check: Mapping[str, Any]):
    print(
        f"Dataset {identifier} · {check['score']:g} of 10 points"
        f" · rules version {check['rules']}"
    )
    for key, label in _ENTRIES.items():
        item: Item = check["items"][key]
        words = item.words.en + (f" ({item.source})" if item.source else "")
        print(f"{label:<24}{_STATES[item.state]:<20}{words}".rstrip())


def _print_catalog(checks: Mapping[str, Mapping[str, Any]], as_csv: bool):
    rules = next(iter(checks.values()))["rules"]
    rows: list[tuple[str | int, ...]] = []
    for key, label in _ENTRIES.items():
        counts = Counter(c["items"][key].state for c in checks.values())
        rows.append((label, *(counts[state] for state in _STATES)))
    header = ("Entry", *_STATES.values())
    if as_csv:
        table = [(*header, "Rules version"), *((*row, rules) for row in rows)]
        csv.writer(sys.stdout).writerows(table)
        return
    mean = sum(check["score"] for check in checks.values()) / len(checks)
    print(
        f"{len(checks)} datasets · {mean:.1f} of 10 points on average"
        f" · rules version {rules}"
    )
    for name, *columns in (header, *rows):
        print(f"{name:<24}" + "".join(f"{value:>20}" for value in columns))


def main(set_site: Callable[[object], None]):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("config", type=Path, help="refresh-settings.json")
    options = parser.add_mutually_exclusive_group()
    options.add_argument(
        "--dataset", metavar="ID", type=str.lower, help="show one dataset"
    )
    options.add_argument(
        "--csv", action="store_true", help="one row per entry"
    )
    options.add_argument(
        "--advertising", action="store_true", help="list possible advertising"
    )
    args = parser.parse_args()
    try:
        config = settings(args.config, set_site)
        bundle, checks = checked_catalog(config)
        if args.advertising:
            from . import upload_groups  # It binds the site, too.

            return upload_groups.show(config, bundle, checks)
        if args.dataset is not None and args.dataset not in checks:
            raise LookupError
    except (*READ_ERRORS, HTTPException, SubprocessError) as error:
        return failed(
            error,
            "Check the dataset ID, the settings and the saved catalog. The "
            "command withdrawals CONFIG list has to work, too.",
        )
    if args.dataset is not None:
        _print_dataset(args.dataset, checks[args.dataset])
    else:
        _print_catalog(checks, args.csv)
    return 0
