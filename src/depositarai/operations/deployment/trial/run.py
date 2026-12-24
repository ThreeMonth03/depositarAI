"""Try the whole site on one machine with one graphics card.

`start` puts everything into one private folder, builds the catalog and starts
the site. If it breaks off, the same command goes on where it stopped. Only
programs on this machine can open the site. `remove` takes away what `start`
made, and nothing else.
"""

import argparse
import gzip
import json
import os
import secrets
import shutil
import subprocess
from contextlib import contextmanager
from http.client import HTTPException
from pathlib import Path

from depositarai import private_io
from depositarai.catalog.bundle import DOCUMENTS_NAME
from depositarai.operations import capacity, image_registry
from depositarai.operations.deployment.refresh.record import NAMESPACE
from depositarai.operations.deployment.trial import (
    catalog,
    chart,
    checks,
    commands,
    inputs,
    models,
)
from depositarai.operations.deployment.trial.commands import TrialError, say
from depositarai.operations.shared.paths import repository_root
from depositarai.operations.shared.source_identity import (
    require_clean_revision,
)

# The website accepts only this address.
ADDRESS = "http://127.0.0.1:18083"
OPEN = (
    "port-forward",
    "--address=127.0.0.1",
    "deployment/web-nginx",
    "18083:8080",
)
SERVE = (
    "catalogStaging.enabled=false",
    "cutover.enabled=true",
    "cutover.gpuEnabled=true",
    "cutover.redisEnabled=true",
)
# The answer model loads with the first question.
SEARCH_SECONDS = 15 * 60


def start(options):
    folder = options.folder.resolve()
    trial = inputs.Trial.load(folder)
    say(checks.graphics_card(first=trial is None))
    site = options.site.read_text(encoding="utf-8")
    if found := list(checks.problems(folder, site, trial)):
        raise TrialError(
            "Nothing was changed. This is in the way of a trial:\n- "
            + "\n- ".join(found)
        )
    if trial is None:
        say("Looking up the images of this commit.")
        trial = inputs.Trial(
            folder=folder,
            mark=secrets.token_hex(8),
            cluster=checks.cluster_id(),
            revision=require_clean_revision(repository_root()),
            site=site,
            images=image_registry.release_images(),
        )
    os.close(private_io.open_directory(folder, create=True))
    with _alone(folder):
        trial.save()
        _start(trial, asked=options.yes)


def _start(trial, *, asked):
    folder = trial.folder
    report = catalog.copy_metadata(trial)
    bundle, found = Path(report["bundle_path"]), report["values"]
    if not (asked or commands.look_up("namespace", NAMESPACE)):
        _ask(found["catalogStaging"])

    say("Downloading what is missing of the models. Together they have 22 GB.")
    models.download(folder)
    inputs.make_secrets(folder)
    [node] = commands.list_all("nodes")
    name = node["metadata"]["name"]
    inputs.create(trial, node, bundle)
    inputs.write(
        folder / chart.VALUES, json.dumps(inputs.values(trial, name, found))
    )

    catalog.build_index(folder)
    say("The index is ready. Creating the user that may only read it.")
    catalog.create_user(trial, bundle)
    say("Starting the site. It downloads the rest of the images first.")
    chart.install(folder, *SERVE)
    chart.wait_until_ready()
    say("Every part runs. Doing a first search, which loads the models.")
    with _way_in():
        commands.wait_for(lambda: _failed_search(bundle), SEARCH_SECONDS)
    say(
        "To open the site, keep this command running:\n\n"
        f"  kubectl {' '.join((*commands.SCOPE, *OPEN))}\n\n"
        f"Then go to {ADDRESS} in a browser on this machine."
    )


@contextmanager
def _alone(folder):
    try:
        with private_io.locked_directory(folder):
            yield
    except BlockingIOError:
        raise TrialError(
            f"Another trial command is working in {folder}."
        ) from None


def _ask(found):
    hours = found["vectorChunkCount"] / catalog.VECTORS_PER_HOUR
    say(
        f"The site has {found['documentCount']:,} datasets, and their texts "
        f"make {found['vectorChunkCount']:,} vectors. With three processor "
        f"cores of our machine that takes about {hours:.1f} hours. Before "
        "that, 22 GB of models and 5 GB of images are downloaded."
    )
    try:
        answer = input("Go on? [y/N] ")
    except EOFError:
        raise TrialError(
            "Nobody answered. To go on without a question, add --yes."
        ) from None
    if answer.strip().lower() not in {"y", "yes"}:
        raise TrialError(
            "Stopped. Nothing runs, and only the metadata was downloaded."
        )


@contextmanager
def _way_in():
    """Let programs of this machine open the site for a moment."""
    with subprocess.Popen(
        ["kubectl", *commands.SCOPE, *OPEN],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as process:
        try:
            yield
        finally:
            # It holds nothing that it would have to put in order.
            process.kill()


def _failed_search(bundle):
    """Search for the first dataset by its title. Say what went wrong."""
    with gzip.open(bundle / DOCUMENTS_NAME) as stream:
        title = json.loads(stream.readline())["title"]
    body = {"query": f"Find data about {title}"[:200], "version": 0}
    site = capacity.Site(ADDRESS)
    try:
        status, _, raw = site("POST", "/api/session", {})
        token = json.loads(raw)["token"]
        status, _, raw = site("POST", "/api/turn", body, token)
        site("DELETE", "/api/session", token=token)
        result = json.loads(raw)["result"]
    except (OSError, HTTPException, ValueError, KeyError):
        return "The site doesn't answer a search yet"
    if status != 200 or result["status"] in {"degraded", "unavailable"}:
        return "The site answers, but not every model works yet"
    cards = (result.get("search") or {}).get("cards", [])
    say(f"The site answers. The first search found {len(cards)} datasets.")
    return None


def remove(options):
    folder = options.folder.resolve()
    trial = inputs.Trial.load(folder)
    if trial is None:
        raise TrialError(
            f"{folder} holds no trial: {inputs.RECORD} is missing"
        )
    with _alone(folder):
        _remove_from_cluster(trial)
        for entry in folder.iterdir():
            if entry.name == models.FOLDER and not options.data:
                continue
            if entry.name != inputs.RECORD:
                _delete(entry)
        # It goes last, so that a removal that broke off can go on.
        (folder / inputs.RECORD).unlink()
    if options.data:
        folder.rmdir()
        say("The trial is gone, with its models and its folder.")
    else:
        say(f"The trial is gone. Its models are still in {folder}.")


def _delete(path):
    if path.is_symlink() or not path.is_dir():
        path.unlink()
        return
    for folder, _, _ in path.walk():
        # The catalog takes away the right to write from finished folders.
        folder.chmod(0o700)
    shutil.rmtree(path)


def _remove_from_cluster(trial):
    if trial.cluster != checks.cluster_id():
        raise TrialError(f"{checks.ANOTHER} Nothing was removed.")
    nodes = commands.list_all("nodes")
    if not any(map(checks.is_here, nodes)):
        raise TrialError(f"{checks.ELSEWHERE} Nothing was removed.")
    namespace = commands.look_up("namespace", NAMESPACE)
    if namespace:
        if checks.labels(namespace).get(checks.MARK_LABEL) != trial.mark:
            raise TrialError(
                "The site in this cluster isn't the trial of this folder. "
                "Nothing was removed."
            )
        commands.kubectl(
            "delete", "namespace", NAMESPACE, "--timeout=10m", timeout=11 * 60
        )
    volumes = [trial.volume(claim) for claim in inputs.VOLUMES]
    commands.kubectl("delete", "pv", *volumes, "--ignore-not-found")
    label = checks.NODE_LABEL
    for node in nodes:
        if checks.labels(node).get(label) == trial.mark:
            name = node["metadata"]["name"]
            commands.kubectl("label", "node", name, f"{label}-")


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    begin = actions.add_parser("start", help="start a trial, or go on with it")
    begin.set_defaults(run=start)
    begin.add_argument(
        "--site",
        type=Path,
        required=True,
        help="file that describes the CKAN site",
    )
    begin.add_argument(
        "--yes",
        action="store_true",
        help="don't ask before the long build of the index",
    )
    end = actions.add_parser("remove", help="remove a trial")
    end.set_defaults(run=remove)
    end.add_argument(
        "--data",
        action="store_true",
        help="delete the downloaded models too",
    )
    for action in (begin, end):
        action.add_argument(
            "--folder",
            type=Path,
            required=True,
            help="private folder on a disk of this machine",
        )
    return parser


def main():
    parser = _parser()
    options = parser.parse_args()
    # The Pods run as the same user, and nobody else needs the files.
    os.umask(0o077)
    try:
        options.run(options)
    except KeyboardInterrupt:
        parser.exit(130, "\nStopped. The same command goes on from here.\n")
    except (
        OSError,
        ValueError,
        image_registry.RegistryError,
        subprocess.SubprocessError,
    ) as error:
        parser.exit(1, f"{error}\n")
