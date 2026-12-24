"""Find out whether a trial can work here, before anything changes."""

import os
import shutil
import stat
from pathlib import Path

from depositarai.operations.deployment.refresh.record import NAMESPACE
from depositarai.operations.deployment.release.capacity import quantity
from depositarai.operations.deployment.trial import commands, models
from depositarai.operations.deployment.trial.commands import TrialError
from depositarai.operations.shared.paths import repository_root
from depositarai.operations.shared.source_identity import (
    require_clean_revision,
)
from depositarai.private_files import is_private_directory
from depositarai.private_io import RECORD_TEMP
from depositarai.site import SiteError, read_site

# The files of the three models that run on the card: 13.8, 5.2 and 2.5 GB.
MODEL_FILES_MIB = 20_470
# Our site has four cards. In a test with eight people, none of them used more
# than 6,881 MiB.
MEASURED_MIB = 4 * 6_881
# What the containers of values-trial.yaml reserve, rounded up.
CPU = 3
MEMORY_GIB = 14
GB = 10**9
# The models, one more copy of the largest download, and the catalog.
FOLDER_GB = 30
# An estimate: 12 GB of images, which k3s keeps packed and unpacked.
IMAGES_GB = 40
K3S = Path("/var/lib/rancher")
MACHINE_ID = Path("/etc/machine-id")
NODE_LABEL = "depositarai-data"
MARK_LABEL = "depositarai-trial"
ELSEWHERE = (
    "The cluster runs on another machine. Use this command there, because the "
    "site reads its files from the disk."
)
ANOTHER = (
    "The trial of this folder is in another cluster. Set KUBECONFIG to the "
    "file for that one. If it's gone, delete the folder yourself."
)
TOOLS = "scripts/operations/k3s-release-tools.sh installs it"
PACKAGE = "it is a package of your system"
PROGRAMS = {
    "curl": PACKAGE,
    "gh": TOOLS,
    "git": PACKAGE,
    "helm": TOOLS,
    "htpasswd": "it is in the package apache2-utils or httpd-tools",
    "kubectl": "k3s brings it",
    "nvidia-container-runtime": "it is in the NVIDIA Container Toolkit",
    "openssl": PACKAGE,
}


def graphics_card(*, first):
    """Return what to know about the memory of the card, or stop the trial.

    Until the first start, other programs may hold a part of the memory. Later
    it is the trial itself.
    """
    needed = (
        f"The models need at least {MODEL_FILES_MIB:,} MiB on an NVIDIA "
        "graphics card, for their files alone."
    )
    if not shutil.which("nvidia-smi"):
        raise TrialError(
            f"{needed} The program nvidia-smi isn't here, so there is no "
            "such card or no driver for it."
        )
    rows = commands.run(
        "nvidia-smi",
        "--query-gpu=name,memory.total,memory.free",
        "--format=csv,noheader,nounits",
    ).splitlines()
    try:
        cards = [
            (name, int(total), int(free))
            for name, total, free in (row.rsplit(", ", 2) for row in rows)
        ]
    except ValueError:
        raise TrialError(
            f"{needed} nvidia-smi doesn't say how much memory this one has."
        ) from None
    found = "; ".join(
        f"{name} with {total:,} MiB, of which {free:,} MiB are free"
        for name, total, free in cards
    )
    size = sum(free if first else total for _, total, free in cards)
    if size < MODEL_FILES_MIB:
        raise TrialError(f"{needed} Found: {found or 'no card'}.")
    if size < MEASURED_MIB:
        return (
            f"Found: {found}. This may be too little: the files need "
            f"{MODEL_FILES_MIB:,} MiB, and on the four cards of our site the "
            f"models needed up to {MEASURED_MIB:,} MiB together."
        )
    return f"Found: {found}. This should be enough for the models."


def problems(folder, site, saved):
    """Name everything that is in the way of a trial.

    :param saved: the trial that this folder holds already, or None
    """
    missing = [name for name in PROGRAMS if not shutil.which(name)]
    for name in missing:
        yield f"The program {name} is missing: {PROGRAMS[name]}."
    if os.getuid() == 0:
        yield (
            "Run this as an ordinary user. The site runs as the same user, "
            "and it must not be root."
        )
    try:
        read_site(site.encode())
    except SiteError as error:
        yield f"The {error}."
    yield from _checkout(site, saved)
    yield from _folder(folder, saved)
    yield from models.problems(folder)
    if "KUBECONFIG" not in os.environ:
        yield "Set KUBECONFIG to the file with the access to your cluster."
    elif "kubectl" not in missing:
        yield from _cluster(saved)


def _checkout(site, saved):
    try:
        revision = require_clean_revision(repository_root())
    except ValueError:
        yield (
            "The checkout has changes of its own, or Git can't read it. The "
            "trial needs one without changes, because it uses the images "
            "that belong to the commit."
        )
        return
    if saved and saved.revision != revision:
        yield (
            f"The trial in this folder belongs to commit {saved.revision}, "
            f"but the checkout is at {revision}. Go back to that commit, or "
            "remove the trial and start again."
        )
    if saved and saved.site != site:
        yield (
            "The trial in this folder was made with another site file. Remove "
            "it and start again."
        )


def _folder(folder, saved):
    there = folder if folder.exists() else folder.parent
    if not there.is_dir():
        yield f"The folder {there} doesn't exist."
        return
    # The folder with the models refuses such a path too, but only later.
    if any(
        mode & 0o022 and not mode & stat.S_ISVTX
        for mode in (path.stat().st_mode for path in (there, *there.parents))
    ):
        yield (
            f"Other users can change a folder on the way to {folder}. Take "
            "this right away with chmod go-w, or use another place."
        )
    if there == folder:
        if not is_private_directory(folder.lstat()):
            yield f"Only you may open the folder: chmod 700 {folder}"
            return
        # A start that was killed at once leaves only its unfinished record.
        names = {
            entry.name
            for entry in folder.iterdir()
            if not RECORD_TEMP.fullmatch(entry.name)
        }
        if not saved and names - {models.FOLDER}:
            yield f"The folder {folder} must be new or empty."
    size = sum(
        entry.lstat().st_size
        for entry in (folder / models.FOLDER).rglob("*")
        if entry.is_file()
    )
    wanted = [(there, max(0, FOLDER_GB * GB - size))]
    if not saved and K3S.is_dir():
        wanted.append((K3S, IMAGES_GB * GB))
    yield from _disk_space(wanted)


def _disk_space(wanted):
    """Add up what goes to the same disk, and compare it with what is free."""
    disks = {}
    for path, size in wanted:
        disks.setdefault(path.stat().st_dev, []).append((path, size))
    for places in disks.values():
        needed = sum(size for _, size in places)
        free = shutil.disk_usage(places[0][0]).free
        if free < needed:
            names = " and ".join(str(path) for path, _ in places)
            yield (
                f"{names}: {needed / GB:.0f} GB of free space are needed, "
                f"and {free / GB:.0f} GB are free."
            )


def _cluster(saved):
    if saved and saved.cluster != cluster_id():
        yield ANOTHER
        return
    nodes = commands.list_all("nodes")
    if len(nodes) != 1:
        yield f"The cluster has {len(nodes)} machines, but a trial needs one."
        return
    [node] = nodes
    status = node["status"]
    if ("Ready", "True") not in {
        (row["type"], row["status"]) for row in status["conditions"]
    }:
        yield "The machine isn't Ready in the cluster: kubectl describe nodes"
    if not is_here(node):
        yield ELSEWHERE
    cpu = quantity(status["allocatable"]["cpu"])
    memory = quantity(status["allocatable"]["memory"]) / 1024**3
    if cpu < CPU or memory < MEMORY_GIB:
        yield (
            f"The site reserves {CPU} processor cores and {MEMORY_GIB} GiB of "
            f"memory. The cluster can give {float(cpu):.1f} and "
            f"{float(memory):.1f}."
        )
    if commands.look_up("runtimeclass", "nvidia") is None:
        yield (
            "The cluster has no RuntimeClass nvidia. Install the NVIDIA "
            "Container Toolkit, and restart k3s."
        )
    yield from _other_site(node, saved.mark if saved else None)


def _other_site(node, mark):
    """Never touch an installation that this folder didn't make."""
    namespace = commands.look_up("namespace", NAMESPACE)
    # Before the first start there is no mark, so any namespace is another's.
    ours = mark and namespace and labels(namespace).get(MARK_LABEL) == mark
    if labels(node).get(NODE_LABEL) not in {None, mark} or (
        namespace and not ours
    ):
        yield (
            "The cluster has a site already, and this folder didn't make it. "
            "A trial needs a cluster of its own."
        )


def cluster_id():
    """Return what no other cluster has, not even a new one in its place."""
    return commands.read("namespace", "kube-system")["metadata"]["uid"]


def is_here(node):
    machine = node["status"]["nodeInfo"]["machineID"]
    return machine == MACHINE_ID.read_text().strip()


def labels(item):
    return item["metadata"].get("labels", {})
