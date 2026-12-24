"""Copy the metadata of the site, and build the index in the cluster."""

import json
import sys

from depositarai.catalog.embedding import MODEL_DIGEST
from depositarai.operations.deployment.trial import chart, commands, inputs
from depositarai.operations.deployment.trial.commands import TrialError, say
from depositarai.operations.shared.paths import repository_root
from depositarai.serialization import strict_json

LAUNCHER = repository_root() / "scripts/depositarai.py"
BUILD = "catalogStaging.enabled=true"
JOB = "catalog-staging"
# With three processor cores of our machine
VECTORS_PER_HOUR = 1_700
HOUR = 60 * 60


def copy_metadata(trial):
    """Download the metadata once, and return what `first-catalog` says."""
    folder = trial.folder
    file = folder / "catalog.json"
    if not file.exists():
        say("Downloading the metadata of all datasets of the site.")
        for name in ("code", "cache"):
            (folder / name).mkdir(mode=0o700, exist_ok=True)
        text = _first_catalog(
            trial,
            "download",
            f"--code={folder / 'code'}",
            f"--cache={folder / 'cache'}",
            f"--embedding-manifest={MODEL_DIGEST}",
        )
        inputs.write(file, text)
    return strict_json(file.read_bytes())


def _first_catalog(trial, *arguments):
    """Run the command in a process that knows the site from its start."""
    return commands.run(
        sys.executable,
        "-B",
        LAUNCHER,
        "first-catalog",
        *arguments,
        env={"DEPOSITAR_SITE": trial.site},
        timeout=6 * HOUR,
    )


def build_index(folder):
    """Let the Job compute all vectors, in as many runs as it needs."""
    file = folder / "stage.json"
    while not file.exists():
        job = commands.look_up("job", JOB)
        if job is None or job["spec"].get("suspend"):
            say("Starting the search engine for the build of the index.")
            chart.install(folder, BUILD, "catalogStaging.suspend=true")
            chart.wait_until_ready()
            chart.install(folder, BUILD, "catalogStaging.suspend=false")
        say(
            "Building the index. If you stop this command, the build goes on "
            "for up to ten hours. Start the command again to continue."
        )
        commands.wait_for(_job_runs, 11 * HOUR)
        result = _job_result()
        if result.get("status") == "vectors-complete":
            inputs.write(file, json.dumps(result))
            return
        # The finished vectors are on the volume, and the next run finds them.
        commands.kubectl("delete", "job", JOB, timeout=5 * 60)
        if result.get("status") != "checkpoint":
            raise TrialError(
                f"The build of the index failed: {result['output']}\nThe "
                "vectors so far are kept. Start the command again to go on."
            )
        say("Ten hours are over. The next run goes on where this one stopped.")


def _job_runs():
    ended = {
        row["type"]
        for row in commands.read("job", JOB)["status"].get("conditions", [])
        if row["status"] == "True"
    }
    return None if ended & {"Complete", "Failed"} else "The build didn't end"


def _job_result():
    """Return the result that the Job printed last, and its output."""
    try:
        text = commands.kubectl("logs", f"job/{JOB}", f"--container={JOB}")
    except TrialError as error:
        return {"output": str(error)}
    output = {"output": text.strip()[-commands.OUTPUT_LIMIT :]}
    try:
        return output | strict_json(text.strip().splitlines()[-1].encode())
    except (ValueError, IndexError):
        return output


def create_user(trial, bundle):
    folder = trial.folder
    (folder / "query").mkdir(mode=0o700, exist_ok=True)
    pod = commands.read("pod", "opensearch-search-0")
    _first_catalog(
        trial,
        "create-user",
        pod["status"]["podIP"],
        f"--stage-result={folder / 'stage.json'}",
        f"--bundle={bundle}",
        f"--ca={folder / 'index-ca/root-ca.pem'}",
        f"--admin-password={folder / 'index-admin'}",
        f"--api-key={folder / 'api-key'}",
        f"--folder={folder / 'query'}",
    )
    inputs.add_read_only_user(folder)
