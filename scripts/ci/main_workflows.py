"""Find the latest decisive result of a main workflow."""

import json
from pathlib import Path

WORKFLOWS = Path(__file__).with_name("main-workflows.json")
EVENTS = ("push", "schedule")
FAILED = {"failure", "timed_out"}
DECISIVE = FAILED | {"success"}
FULL_PUSH_GATES = {
    "ci.yml": {
        "validate",
        "private-website",
        "observability-offline",
        "Python lock audit",
        "Build reader handbook",
        "Copy-paste ratchet",
    },
}


def attempt_jobs(run):
    path = f"actions/runs/{run['id']}/attempts/{run['run_attempt']}"
    return f"{path}/jobs?per_page=100"


def decisive(api, workflow, run):
    if run["conclusion"] not in DECISIVE:
        return False
    if run["conclusion"] != "success" or run["event"] != "push":
        return True
    names = FULL_PUSH_GATES.get(workflow)
    if names is None:
        filenames = {name: path for path, name in workflows().items()}
        names = FULL_PUSH_GATES.get(filenames.get(run.get("name"), ""))
    if names is None:
        return True
    jobs = api(attempt_jobs(run))["jobs"]
    return any(
        job["name"] in names and job["conclusion"] == "success" for job in jobs
    )


def workflows():
    return json.loads(WORKFLOWS.read_text(encoding="utf-8"))


def run_order(run):
    # Reruns share a creation date and run ID.
    return run["created_at"], run["id"], run["run_attempt"]


def _latest_event_result(api, workflow, event):
    path = f"actions/workflows/{workflow}/runs?branch=main&event={event}"
    recent = api(f"{path}&per_page=100")["workflow_runs"]
    for run in sorted(recent, key=run_order, reverse=True):
        if decisive(api, workflow, run):
            return run
        # The run list only exposes each run's latest attempt.
        attempts = f"actions/runs/{run['id']}/attempts"
        for number in range(run["run_attempt"] - 1, 0, -1):
            attempt = api(f"{attempts}/{number}")
            if decisive(api, workflow, attempt):
                return attempt
    if not recent:
        return None

    # Let GitHub find older runs with decisive latest attempts.
    runs = []
    for conclusion in sorted(DECISIVE):
        page = api(f"{path}&per_page=1&status={conclusion}")
        runs.extend(page["workflow_runs"])
    results = (run for run in runs if decisive(api, workflow, run))
    return max(results, key=run_order, default=None)


def latest_completed(api, workflow):
    """Return the latest decisive attempt across main workflow triggers."""
    results = (_latest_event_result(api, workflow, event) for event in EVENTS)
    return max((run for run in results if run), key=run_order, default=None)
