"""Install the chart for one step of a trial, and wait for its parts."""

from depositarai.operations.deployment.release.commands import HELM_HISTORY
from depositarai.operations.deployment.trial import commands, inputs

RELEASE = "shadow"
CHART = inputs.DEPLOY / "k3s/chart"
TRIAL_VALUES = inputs.DEPLOY / "k3s/values-trial.yaml"
VALUES = "values.json"
HELM_SECONDS = 10 * 60
# The first start downloads the images, 12 GB.
READY_SECONDS = 2 * 60 * 60


def options(folder, *switches):
    return (
        f"--values={TRIAL_VALUES}",
        f"--values={folder / VALUES}",
        f"--set={','.join(switches)}",
    )


def install(folder, *switches):
    commands.run(
        "helm",
        "upgrade",
        "--install",
        RELEASE,
        CHART,
        *commands.SCOPE,
        *HELM_HISTORY,
        *options(folder, *switches),
        timeout=HELM_SECONDS,
    )


def wait_until_ready():
    commands.wait_for(_not_ready, READY_SECONDS)


def _not_ready():
    """Name the parts that don't run yet, and why."""
    rows = commands.list_all("deployments,statefulsets")
    missing = [
        row["metadata"]["name"]
        for row in rows
        if row["status"].get("observedGeneration", 0)
        < row["metadata"]["generation"]
        or min(
            row["status"].get(count, 0)
            for count in ("updatedReplicas", "readyReplicas")
        )
        < row["spec"]["replicas"]
    ]
    if not missing:
        return None
    reasons = {
        state["state"]["waiting"]["reason"]
        for pod in commands.list_all("pods")
        for state in pod["status"].get("containerStatuses", [])
        if "waiting" in state["state"]
    }
    return f"Not ready: {', '.join(missing)}. {', '.join(sorted(reasons))}"
