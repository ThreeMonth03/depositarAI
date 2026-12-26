"""Let the site read its catalog again every night, and check it every hour.

The refresh works in the folder of the site. It runs from this checkout and
with the kubeconfig of this user.
"""

import os
import pwd
import subprocess
import sys
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

from depositarai.operations.catalog import build_index, build_records
from depositarai.operations.deployment.install import catalog, inputs
from depositarai.operations.deployment.refresh import status
from depositarai.operations.deployment.refresh.record import API, START, STATE
from depositarai.operations.deployment.release import units
from depositarai.operations.deployment.release.commands import _require
from depositarai.operations.deployment.release.settings import get

SETTINGS = "refresh-settings.json"
RELEASE = "depositarai.operations.deployment.release.run"
# systemd has a file here for each user whose timers go on after a logout.
LINGER = Path("/var/lib/systemd/linger")


def require_prepared(folder: Path):
    """Refuse a machine on which the timers can't always run for this site."""
    lingers = (LINGER / pwd.getpwuid(os.getuid()).pw_name).exists()
    able = lingers and os.access(status.STATUS_FILE.parent, os.W_OK)
    _require(able, "the machine isn't prepared for the nightly refresh")
    others = holder() not in (None, folder)
    _require(not others, "another site here has the nightly refresh")


def holder():
    """Return the folder of the site whose refresh is on, or None."""
    if not (units.user_unit_directory() / units.SERVICE).exists():
        return None
    return units.installed_refresh()[1].parent if units.is_on() else None


def turn_on(
    folder: Path,
    namespace: str,
    record: Mapping[str, Any],
    embedding: Mapping[str, Any],
    files: Mapping[str, Any],
):
    """Write what the refresh reads, and start its timers.

    :param record: the first catalog of the site, and the version that runs
    :param embedding: the image and the settings that compute the vectors
    :param files: the limits for reading files of new datasets
    """
    site = os.environ.get("DEPOSITAR_SITE", "")
    site = {"SITE_NAMESPACE": namespace, "DEPOSITAR_SITE": site}
    work, private = folder / "build" / record["bundle_id"], folder / "private"
    known = ("bundle_id", "bundle_path", "manifest", "documents", "revision")
    seed = {name: record[name] for name in known}
    if "catalog_day" in record:
        seed["catalog_day"] = record["catalog_day"]
    built = catalog.read(work, build_index.COMPLETION)
    seed["vectors_sha256"] = built["vectors_sha256"]
    value = {
        "environment": site,
        "root": str(folder),
        "cache_claim": "cache",
        "kubeconfig": str(Path(os.environ["KUBECONFIG"]).absolute()),
        "api_key": str(private / "api_key"),
        "admin_password": str(private / "index-admin"),
        "ca": str(private / inputs.INDEX_CA),
        "embedding": embedding,
        "seed": seed,
        "files": files,
    }
    build_records.write_record(folder, SETTINGS, value, replace=True)
    if not (folder / STATE).exists():
        # The image that made the vectors, which can be older than this one
        made = catalog.read(work, catalog.SERVICE)["embedding"]["services"]
        image = made["ollama-embedding"]["image"]
        inputs.write(folder / units.COMPARED, image.rpartition("@")[2])
        uid = get(namespace, "service", API, output="jsonpath={.metadata.uid}")
        active = {**seed, "slot": "seed"}
        state = {"active": active, "service_uid": uid.decode()}
        build_records.write_record(folder, STATE, state)
    python = sys.executable
    ended = subprocess.run(
        [python, "-B", "-m", RELEASE, "--refresh-units"]
        + [python, folder / SETTINGS],
        cwd=inputs.ROOT,
        check=False,
        env={**os.environ, "PYTHONPATH": "src", **site},
    )
    if ended.returncode:
        # A refresh would mix the vectors of two images.
        with suppress(ValueError):
            units.switch_timers("disable")
    reason = "the timers of the refresh don't start. The lines above say why"
    _require(not ended.returncode, reason)
    units.switch_timers("enable")
    print(f"The site reads its catalog again every day at {START:%H:%M} UTC.")
