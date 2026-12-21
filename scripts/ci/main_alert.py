"""Keep one rolling tracking Issue per required workflow on main."""

import json
import os
import subprocess
from pathlib import Path

from scripts.ci import main_workflows

LABELS = ["bug", "area:ci", "priority:P1"]


def api(repo, path, *flags, payload=None):
    args = ["gh", "api", f"repos/{repo}/{path}", *flags]
    if payload is not None:
        args.extend(("--input", "-"))
    response = subprocess.run(
        args,
        check=True,
        stdout=subprocess.PIPE,
        text=True,
        timeout=60,
        input=json.dumps(payload) if payload is not None else None,
    )
    return json.loads(response.stdout)


def tracking_issue(request, title):
    pages = request(
        "issues?state=all&creator=github-actions%5Bbot%5D&per_page=100",
        "--paginate",
        "--slurp",
    )
    return next(
        (
            row
            for page in pages
            for row in page
            if row["title"] == title and "pull_request" not in row
        ),
        None,
    )


def first_failed_step(job):
    failed = [
        step
        for step in job.get("steps") or []
        if step["conclusion"] in main_workflows.FAILED
    ]
    return (
        min(failed, key=lambda step: step["number"])["name"]
        if failed
        else "No failing step reported"
    )


def failure_body(request, name, run):
    pages = request(
        f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs"
        "?per_page=100",
        "--paginate",
        "--slurp",
    )
    failures = [
        f"- **{job['name']}** · {first_failed_step(job)}"
        for page in pages
        for job in page["jobs"]
        if job["conclusion"] in main_workflows.FAILED
    ]
    summary = "\n".join(failures or ["No failing job or step reported."])
    return (
        f"**{name}** ended with `{run['conclusion']}` on `main`.\n\n"
        f"Commit `{run['head_sha']}` · [Workflow run]({run['html_url']})\n\n"
        f"Failing jobs and their first failing steps\n\n{summary}\n"
    )


def report(request, name, run):
    title = f"Main is failing · {name}"
    issue = tracking_issue(request, title)
    if run["conclusion"] == "success":
        if issue and issue["state"] == "open":
            path = f"issues/{issue['number']}"
            request(
                f"{path}/comments",
                "--method",
                "POST",
                payload={"body": f"[{name} is green]({run['html_url']})."},
            )
            request(
                path,
                "--method",
                "PATCH",
                payload={"state": "closed", "state_reason": "completed"},
            )
        return
    body = failure_body(request, name, run)
    if issue is None:
        request(
            "issues",
            "--method",
            "POST",
            payload={"title": title, "body": body, "labels": LABELS},
        )
    elif issue["state"] == "closed" or issue["body"] != body:
        request(
            f"issues/{issue['number']}",
            "--method",
            "PATCH",
            payload={"body": body, "state": "open", "labels": LABELS},
        )


def handle(event, request):
    run = event["workflow_run"]
    name = event["workflow"]["name"]
    if not (
        event["action"] == "completed"
        and run["head_branch"] == "main"
        and run["event"] in main_workflows.EVENTS
        and run["conclusion"] in main_workflows.DECISIVE
        and name in main_workflows.workflows().values()
    ):
        return
    latest = main_workflows.latest_completed(request, run["workflow_id"])
    # Reconcile against GitHub when same-workflow events arrive out of order.
    if latest and main_workflows.run_order(latest) >= main_workflows.run_order(
        run
    ):
        run = latest
    elif not main_workflows.decisive(
        request, run["workflow_id"], run | {"name": name}
    ):
        return
    report(request, name, run)


def main():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    repo = os.environ["GITHUB_REPOSITORY"]

    def request(path, *flags, payload=None):
        return api(repo, path, *flags, payload=payload)

    handle(event, request)


if __name__ == "__main__":
    main()
