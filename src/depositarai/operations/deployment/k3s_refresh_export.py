"""Write the routed catalog as one SQLite file for people to download."""

import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from depositarai import eligibility, private_io
from depositarai.catalog import export
from depositarai.catalog.bundle import RESOURCE_CONTEXT_NAME
from depositarai.serialization import strict_json

# A refresh starts at 19:30 UTC at the earliest, and systemd stops it after 76
# minutes. The file takes seconds, so two minutes are plenty.
LATEST_START = "20:44"


def write(config, result):
    """Replace the file after a refresh, also if the catalog is unchanged.

    The withdrawal list can have changed nevertheless. The result is recorded
    and printed before this. A failure only leaves the older file in place.
    """
    if result["status"] not in {"refreshed", "unchanged"}:
        return
    if datetime.now(timezone.utc).strftime("%H:%M") >= LATEST_START:
        print("k3s_refresh_catalog_file_skipped too_late", file=sys.stderr)
        return
    try:
        _write(strict_json(config.read_bytes()))
    except Exception as error:  # noqa: BLE001
        detail = type(error).__name__
        print(f"k3s_refresh_catalog_file_failed {detail}", file=sys.stderr)


def _write(config):
    # Both modules need the refresh, which imports this one.
    from depositarai.operations.deployment import k3s_refresh, k3s_visibility

    root = Path(config["root"])
    with private_io.locked_directory(root) as fd:
        cluster = k3s_refresh.Cluster(config, time.monotonic() + 60)
        active, name = k3s_visibility.routed_inputs(cluster, config, fd)
        listed = cluster.get("configmap", name)["data"][eligibility.FILE_NAME]
    withdrawn = eligibility.parse(listed.encode("ascii")).ids
    bundle = Path(active["bundle_path"])
    records = export.read_records(bundle / "source.jsonl.gz")
    export.export(
        (item for item in records if item["id"].lower() not in withdrawn),
        root / "catalog.sqlite",
        contents=export.read_contents(bundle / RESOURCE_CONTEXT_NAME),
    )
