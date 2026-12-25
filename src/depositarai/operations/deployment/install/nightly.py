"""Let the site read its catalog again every night, and check it every hour.

The refresh works in the folder of the site. It runs from this checkout and
with the kubeconfig of this user.
"""

import os
import pwd
import subprocess
import sys
from pathlib import Path

from depositarai.operations.catalog import execution, vectors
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


def prepared():
    """Tell whether the timers can always run, and say how a night was."""
    lingers = (LINGER / pwd.getpwuid(os.getuid()).pw_name).exists()
    return lingers and os.access(status.STATUS_FILE.parent, os.W_OK)


def turn_on(folder, namespace, record, embedding, files):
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
    built = catalog.read(work, vectors.COMPLETION)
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
    execution.write_record(folder, SETTINGS, value, replace=True)
    # This release brought the image, so nobody has to compare its vectors.
    image = embedding["services"]["ollama-embedding"]["image"]
    inputs.write(folder / units.COMPARED, image.rpartition("@")[2])
    python = sys.executable
    ended = subprocess.run(
        [python, "-B", "-m", RELEASE, "--refresh-units"]
        + [python, folder / SETTINGS],
        cwd=inputs.ROOT,
        check=False,
        env={**os.environ, "PYTHONPATH": "src", **site},
    )
    reason = "the timers of the refresh don't start. The lines above say why"
    _require(not ended.returncode, reason)
    if not (folder / STATE).exists():
        uid = get(namespace, "service", API, output="jsonpath={.metadata.uid}")
        active = {**seed, "slot": "seed"}
        state = {"active": active, "service_uid": uid.decode()}
        execution.write_record(folder, STATE, state)
    units.switch_timers("enable")
    print(f"The site reads its catalog again every day at {START:%H:%M} UTC.")
