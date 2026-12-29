"""Let the site read its catalog again every night, and check it every hour.

The refresh works in the folder of the site. It runs from this checkout and
with the kubeconfig of this user.
"""

import fcntl
import os
import pwd
import subprocess
import sys
from collections.abc import Mapping
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from depositarai.operations import recipe_hash
from depositarai.operations.catalog import build_index, build_records
from depositarai.operations.deployment.install import catalog, inputs
from depositarai.operations.deployment.refresh import status
from depositarai.operations.deployment.refresh.record import (
    API,
    SETTINGS,
    STATE,
    first_state,
)
from depositarai.operations.deployment.refresh.timing import start_time
from depositarai.operations.deployment.release import units
from depositarai.operations.deployment.release.commands import _require
from depositarai.operations.deployment.release.settings import get
from depositarai.serialization import strict_json

RELEASE = "depositarai.operations.deployment.release.run"
# systemd has a file here for each user whose timers go on after a logout.
LINGER = Path("/var/lib/systemd/linger")


@contextmanager
def reserve_timers(folder: Path):
    """Keep the check and the installation of the shared timers together."""
    lingers = (LINGER / pwd.getpwuid(os.getuid()).pw_name).exists()
    able = lingers and os.access(status.STATUS_FILE.parent, os.W_OK)
    _require(able, "the machine isn't prepared for the nightly refresh")
    # The lock on the site folder can't exclude an install in another folder.
    fd = os.open(status.STATUS_FILE.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(
                "another site here has the nightly refresh"
            ) from None
        _require(
            holder() in (None, folder),
            "another site here has the nightly refresh",
        )
        yield
    finally:
        os.close(fd)


def holder():
    """Return the folder of the site whose refresh is on, or None."""
    directory = units.user_unit_directory()
    services = [
        name
        for name in (units.SERVICE, units.VISIBILITY)
        if (directory / name).exists()
    ]
    if not services or not units.is_on():
        return None
    roots = {units.installed_refresh(name)[1].parent for name in services}
    _require(len(roots) == 1, "another site here has the nightly refresh")
    return roots.pop()


def warn_about_vectors(folder: Path):
    """Say before an update that it stops the refresh of this site."""
    saved = catalog.read(folder, SETTINGS)
    if not saved or "embedding" not in saved:
        return
    image = saved["embedding"]["services"]["ollama-embedding"]["image"]
    recipe = recipe_hash.published_recipes()["filtered-embedding"]
    if f":{recipe}@" not in image:
        print(
            "Warning: this version has another image of the embedding. After "
            "the update, the refresh stays off until you make the catalog "
            "anew. See update-the-site.md."
        )


def configure(
    folder: Path,
    namespace: str,
    record: Mapping[str, Any],
    embedding: Mapping[str, Any] | None,
    refresh: Mapping[str, Any],
):
    """Write the settings for withdrawals, and start timers if requested.

    :param record: the first catalog of the site, and the version that runs
    :param embedding: the model for a refresh, or None for manual use only
    :param refresh: the start of the refresh, and its limits for files
    """
    source = os.environ.get("DEPOSITAR_SITE", "")
    site = {"SITE_NAMESPACE": namespace, "DEPOSITAR_SITE": source}
    # The previous installer compares the full settings of the first copy.
    first = catalog.read(folder, catalog.RECORD)
    if first and "site" in first and first["site"] != source:
        first["site"] = source
        build_records.write_record(folder, catalog.RECORD, first, replace=True)
    work, private = folder / "build" / record["bundle_id"], folder / "private"
    known = ("bundle_id", "bundle_path", "manifest", "documents", "revision")
    seed = {name: record[name] for name in known}
    seed["slot"] = record["slot"]
    if "catalog_day" in record:
        seed["catalog_day"] = record["catalog_day"]
    built = catalog.read(work, build_index.COMPLETION)
    seed["vectors_sha256"] = built["vectors_sha256"]
    value = {
        "environment": site,
        "root": str(folder),
        "kubeconfig": str(Path(os.environ["KUBECONFIG"]).absolute()),
        "api_key": str(private / "api_key"),
        "seed": seed,
    }
    if embedding is not None:
        value.update(
            {
                "cache_claim": "cache",
                "admin_password": str(private / "index-admin"),
                "ca": str(private / inputs.INDEX_CA),
                "embedding": embedding,
                "files": refresh["files"],
            }
        )
        if "start" in refresh:
            value["start"] = refresh["start"]
    build_records.write_record(folder, SETTINGS, value, replace=True)
    if embedding is None:
        if holder() == folder:
            units.switch_timers("disable")
        return
    _start(folder, namespace, seed, site)
    start = start_time(refresh)
    print(f"The site reads its catalog again every day at {start:%H:%M} UTC.")


def _start(
    folder: Path,
    namespace: str,
    seed: Mapping[str, Any],
    site: Mapping[str, str],
):
    if not (folder / STATE).exists():
        service = strict_json(get(namespace, "service", API, output="json"))
        state = first_state(seed, service)
        # The image that made the vectors, which can be older than this one
        work = folder / "build" / seed["bundle_id"]
        made = catalog.read(work, catalog.SERVICE)["embedding"]["services"]
        image = made["ollama-embedding"]["image"]
        inputs.write(folder / units.COMPARED, image.rpartition("@")[2])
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
