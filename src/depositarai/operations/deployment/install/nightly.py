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

from depositarai.operations.catalog import build_index, build_records
from depositarai.operations.deployment.install import catalog, inputs
from depositarai.operations.deployment.refresh import status
from depositarai.operations.deployment.refresh.record import (
    API,
    SETTINGS,
    START,
    STATE,
    initial_catalog,
)
from depositarai.operations.deployment.release import units
from depositarai.operations.deployment.release.commands import _require
from depositarai.operations.deployment.release.settings import get

RELEASE = "depositarai.operations.deployment.release.run"
# systemd has a file here for each user whose timers go on after a logout.
LINGER = Path("/var/lib/systemd/linger")


@contextmanager
def reserve_timers(folder: Path):
    """Keep the check and the installation of the shared timers together."""
    lingers = (LINGER / pwd.getpwuid(os.getuid()).pw_name).exists()
    able = lingers and os.access(status.STATUS_FILE.parent, os.W_OK)
    _require(able, "the machine isn't prepared for the nightly refresh")
    # The site lock alone can't exclude an install in another folder.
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


def configure(
    folder: Path,
    namespace: str,
    record: Mapping[str, Any],
    embedding: Mapping[str, Any] | None,
    files: Mapping[str, Any],
):
    """Write the settings for withdrawals, and start timers if requested.

    :param record: the first catalog of the site, and the version that runs
    :param embedding: the model for a refresh, or None for manual use only
    :param files: the limits for reading files of new datasets
    """
    site = os.environ.get("DEPOSITAR_SITE", "")
    site = {"SITE_NAMESPACE": namespace, "DEPOSITAR_SITE": site}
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
                "files": files,
            }
        )
    build_records.write_record(folder, SETTINGS, value, replace=True)
    if embedding is None:
        if holder() == folder:
            units.switch_timers("disable")
        return
    _start(folder, namespace, seed, site)


def _start(
    folder: Path,
    namespace: str,
    seed: Mapping[str, Any],
    site: Mapping[str, str],
):
    if not (folder / STATE).exists():
        # The image that made the vectors, which can be older than this one
        work = folder / "build" / seed["bundle_id"]
        made = catalog.read(work, catalog.SERVICE)["embedding"]["services"]
        image = made["ollama-embedding"]["image"]
        inputs.write(folder / units.COMPARED, image.rpartition("@")[2])
        uid = get(namespace, "service", API, output="jsonpath={.metadata.uid}")
        active = initial_catalog(seed)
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
