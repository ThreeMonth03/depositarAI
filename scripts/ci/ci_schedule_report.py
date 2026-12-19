"""Capture and report GitHub Actions scheduling with read-only GET requests.

Count distinct run IDs and all job IDs (including reruns and skipped records).
Sum elapsed job seconds before rounding to the nearest minute, half up.
Round cancelled share to one decimal place, half up, using unrounded seconds.
Queue wait uses median (half up to a second) and nearest-rank p90.
"""

import argparse
import html
import json
import math
import os
import subprocess
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from statistics import median
from urllib.parse import urlencode

import tomllib

from scripts.ci.ci_job import MANIFEST

PR_EVENTS = {"pull_request", "pull_request_target"}
DRAFT_EVENTS = {"converted_to_draft": True, "ready_for_review": False}
FAILED = {"failure", "timed_out", "startup_failure"}
READY_SECONDS = 60
LOW_QUOTA = 50
MAX_REQUESTS = 2000


def gh_get(method: str, endpoint: str) -> tuple[int, dict, dict | list]:
    if method != "GET":
        raise ValueError("the scheduling report only reads from GitHub")
    result = subprocess.run(
        ["gh", "api", "--method", method, "--include", endpoint],
        capture_output=True,
        check=False,
        timeout=90,
    )
    header, _, body = result.stdout.replace(b"\r\n", b"\n").partition(b"\n\n")
    status = header.split(b" ", 2)
    if len(status) < 2 or not status[0].startswith(b"HTTP/"):
        raise ValueError("gh api returned no HTTP response")
    headers = dict(
        line.lower().split(": ", 1)
        for line in header.decode().splitlines()[1:]
        if ": " in line
    )
    return int(status[1]), headers, json.loads(body)


class Reader:
    """Meter each page, including retry requests, against one budget."""

    def __init__(self, limit=MAX_REQUESTS, adapter=gh_get, clock=time):
        self.limit = limit
        self.adapter = adapter
        self.clock = clock
        self.requests = 0
        self.resume_at = 0

    def get(self, path: str, **query) -> tuple[dict | list, bool]:
        endpoint = f"{path}?{urlencode(query)}" if query else path
        for _ in range(2):
            if self.requests >= self.limit:
                raise ValueError("GitHub API request cap reached")
            delay = self.resume_at - self.clock.time()
            if delay > 0:
                self.clock.sleep(delay)
            self.requests += 1
            status, headers, body = self.adapter("GET", endpoint)
            throttled = status == 429 or (
                status == 403
                and "secondary rate limit" in body.get("message", "").lower()
            )
            self.back_off(throttled, headers)
            if status == 200:
                return body, 'rel="next"' in headers.get("link", "")
            if status not in {403, 429} or self.resume_at <= self.clock.time():
                break
        raise ValueError(f"GitHub GET failed with HTTP {status}")

    def back_off(self, throttled: bool, headers: dict) -> None:
        if (
            int(headers.get("x-ratelimit-remaining", LOW_QUOTA + 1))
            <= LOW_QUOTA
        ):
            self.resume_at = int(headers["x-ratelimit-reset"]) + 1
        if "retry-after" in headers or throttled:
            retry = self.clock.time() + int(headers.get("retry-after", 60))
            self.resume_at = max(retry, self.resume_at)

    def pages(self, path, key=None, first=None, **query):
        page = 1
        body, more = first or self.get(path, page=page, per_page=100, **query)
        while True:
            yield from body if key is None else body[key]
            if not more:
                return
            page += 1
            body, more = self.get(path, page=page, per_page=100, **query)


def timestamp(value: str) -> int:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.microsecond:
        raise ValueError("timestamps require a timezone and whole seconds")
    return int(parsed.timestamp())


def iso(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def runs_in(reader, base, start, end, **filters):
    """Split inclusive API searches at the 1,000-result search ceiling."""
    if start >= end:
        return
    path = f"{base}/actions/runs"
    query = dict(created=f"{iso(start)}..{iso(end - 1)}", **filters)
    first = reader.get(path, page=1, per_page=100, **query)
    if first[0]["total_count"] < 1000:
        yield from reader.pages(path, "workflow_runs", first, **query)
        return
    if end - start <= 1:
        raise ValueError("GitHub Actions search ceiling reached in one second")
    mid = (start + end) // 2
    yield from runs_in(reader, base, start, mid, **filters)
    yield from runs_in(reader, base, mid, end, **filters)


def by_id(records):
    return {record["id"]: record for record in records}


def head_key(run):
    repo = run.get("head_repository") or {}
    return repo.get("full_name"), run["head_branch"]


def matches(run, pr):
    refs = {ref["number"] for ref in run["pull_requests"]}
    if refs:
        return pr["number"] in refs
    head = pr["head"]
    return (
        run["event"] in PR_EVENTS | {"push"}
        and head["repo"] is not None
        and head_key(run) == (head["repo"]["full_name"], head["ref"])
        and during_pr(pr, timestamp(run["created_at"]))
    )


def during_pr(pr, when):
    return timestamp(pr["created_at"]) <= when and (
        not pr["closed_at"] or when <= timestamp(pr["closed_at"])
    )


def run_prs(reader, base, runs):
    """Find PRs when Actions omits its pull_requests association."""
    numbers = {ref["number"] for run in runs for ref in run["pull_requests"]}
    branches = {
        (repo.split("/")[0], branch)
        for repo, branch in map(head_key, runs)
        if repo and branch
    }
    pulls = {
        pr["number"]: pr
        for owner, branch in sorted(branches)
        for pr in reader.pages(
            f"{base}/pulls", state="all", head=f"{owner}:{branch}"
        )
    }
    for number in sorted(numbers - pulls.keys()):
        pulls[number] = reader.get(f"{base}/pulls/{number}")[0]
    return pulls.values()


def collect_runs(reader, base, args, now):
    if args.window:
        start, end = map(timestamp, args.window)
        if start >= end:
            raise ValueError("window start must precede end")
        runs = by_id(runs_in(reader, base, start, end))
        return runs, run_prs(reader, base, runs.values())
    pulls = [
        reader.get(f"{base}/pulls/{number}")[0]
        for number in sorted(set(args.pr))
    ]
    runs = {}
    for pr in pulls:
        start = timestamp(pr["created_at"])
        end = timestamp(pr["closed_at"]) if pr["closed_at"] else now
        candidates = runs_in(
            reader, base, start, end + 1, branch=pr["head"]["ref"]
        )
        runs.update(by_id(run for run in candidates if matches(run, pr)))
    return runs, pulls


def capture(reader, args):
    """Collect raw API objects and the manifest needed to replay the report."""
    base = f"repos/{args.repo}"
    now = int(time.time())
    manifest = tomllib.loads(args.manifest.read_text())["jobs"]
    runs, pulls = collect_runs(reader, base, args, now)
    prs = {
        pr["number"]: {
            "pull": pr,
            "timeline": list(
                reader.pages(f"{base}/issues/{pr['number']}/timeline")
            ),
        }
        for pr in pulls
        if args.pr or any(matches(run, pr) for run in runs.values())
    }
    jobs = {
        run_id: list(
            by_id(
                reader.pages(
                    f"{base}/actions/runs/{run_id}/jobs", "jobs", filter="all"
                )
            ).values()
        )
        for run_id in runs
    }
    return {
        "repository": args.repo,
        "captured_at": iso(now),
        "window": args.window,
        "requested_prs": args.pr,
        "requests": reader.requests,
        "manifest": manifest,
        "pull_requests": list(prs.values()),
        "runs": list(runs.values()),
        "jobs": jobs,
    }


def half_up(value, places=0) -> Decimal:
    quantum = Decimal(1).scaleb(-places)
    return Decimal(value).quantize(quantum, rounding=ROUND_HALF_UP)


def ratio(part, total):
    return float(half_up(Decimal(part) * 100 / total, 1)) if total else None


def started(job):
    # GitHub populates start/end timestamps even for jobs that never ran.
    return bool(
        job.get("started_at")
        and job["conclusion"] != "skipped"
        and job.get("runner_id")
    )


def elapsed(job, start, end):
    if job.get(start) and job.get(end):
        seconds = timestamp(job[end]) - timestamp(job[start])
        if seconds >= 0:
            return seconds
    return None


def totals(runs, jobs):
    seconds = cancelled_seconds = 0
    queue = []
    for job in filter(started, jobs):
        duration = elapsed(job, "started_at", "completed_at") or 0
        seconds += duration
        if job["conclusion"] == "cancelled":
            cancelled_seconds += duration
        wait = elapsed(job, "created_at", "started_at")
        if wait is not None:
            queue.append(wait)
    queue.sort()
    return {
        "runs": len(runs),
        "jobs": len(jobs),
        "runner_minutes": int(half_up(Decimal(seconds) / 60)),
        "cancelled_runs": sum(
            run["conclusion"] == "cancelled" for run in runs
        ),
        "cancelled_jobs": sum(
            job["conclusion"] == "cancelled" for job in jobs
        ),
        "cancelled_minutes": int(half_up(Decimal(cancelled_seconds) / 60)),
        "cancelled_percent": ratio(cancelled_seconds, seconds),
        "queue_samples": len(queue),
        "queue_median_seconds": int(half_up(median(queue))) if queue else None,
        "queue_p90_seconds": queue[math.ceil(len(queue) * 0.9) - 1]
        if queue
        else None,
    }


def draft_events(entry):
    return sorted(
        (
            (timestamp(event["created_at"]), DRAFT_EVENTS[event["event"]])
            for event in entry["timeline"]
            if event["event"] in DRAFT_EVENTS
        ),
        key=lambda event: event[0],
    )


def draft_at(entry, events, when):
    if not during_pr(entry["pull"], when):
        return False
    states = [draft for at, draft in events if at <= when]
    if states:
        return states[-1]
    return not events[0][1] if events else entry["pull"]["draft"]


def ready_at(run, events):
    if run["event"] not in PR_EVENTS:
        return None
    created = timestamp(run["created_at"])
    for at, draft in reversed(events):
        if at <= created:
            return at if not draft and created - at <= READY_SECONDS else None
    return None


def lane_index(manifest):
    lanes = defaultdict(dict)
    for entry in manifest.values():
        if "workflow" not in entry:
            continue
        steps = lanes[entry["workflow"]].setdefault(entry["job"], {})
        steps[entry.get("step")] = entry["container"]
    return lanes


def lane_type(workflow, job, lanes):
    configs = lanes.get(Path(workflow).stem, {})
    name = job["name"].split(" (", 1)[0]
    if name in configs:
        types = set(configs[name].values())
    else:
        steps = {step["name"] for step in job["steps"]}
        types = {
            container
            for config in configs.values()
            for step, container in config.items()
            if step in steps
        }
    if True in types:
        return "container"
    return "non-container" if types else "unclassified"


def repository_run(run):
    return run["path"].startswith(".github/workflows/")


def scheduling(runs, jobs, entries):
    draft_jobs = unknown = 0
    ready = {}
    events = {
        entry["pull"]["number"]: draft_events(entry) for entry in entries
    }
    for run in sorted(runs, key=lambda row: (row["created_at"], row["id"])):
        if not repository_run(run):
            continue
        candidates = [
            entry for entry in entries if matches(run, entry["pull"])
        ]
        run_jobs = jobs[str(run["id"])]
        if len(candidates) != 1:
            if candidates or run["event"] in PR_EVENTS:
                unknown += sum(map(started, run_jobs))
            continue
        entry = candidates[0]
        number = entry["pull"]["number"]
        draft_jobs += count_draft_starts(entry, events[number], run_jobs)
        at = ready_at(run, events[number])
        if at is not None:
            ready.setdefault((number, at, run["path"]), run)
    return draft_jobs, unknown, ready.values()


def count_draft_starts(entry, events, jobs):
    return sum(
        draft_at(entry, events, timestamp(job["started_at"]))
        for job in filter(started, jobs)
    )


def failures(ready, jobs, lanes):
    counts = {
        name: Counter(jobs=0, jobs_failed=0, runs=0, runs_failed=0)
        for name in ("container", "non-container", "unclassified")
    }
    for run in ready:
        outcomes = defaultdict(list)
        for job in jobs[str(run["id"])]:
            conclusion = job["conclusion"]
            if job["run_attempt"] == 1 and conclusion in FAILED | {"success"}:
                kind = lane_type(run["path"], job, lanes)
                outcomes[kind].append(conclusion in FAILED)
        for kind, failed in outcomes.items():
            counts[kind].update(
                jobs=len(failed),
                jobs_failed=sum(failed),
                runs=1,
                runs_failed=int(any(failed)),
            )
    return {
        name: dict(
            count,
            job_failure_percent=ratio(count["jobs_failed"], count["jobs"]),
            run_failure_percent=ratio(count["runs_failed"], count["runs"]),
        )
        for name, count in counts.items()
    }


def report(snapshot):
    runs = snapshot["runs"]
    jobs = {str(key): value for key, value in snapshot["jobs"].items()}
    draft, unknown, ready = scheduling(runs, jobs, snapshot["pull_requests"])
    return {
        **totals(runs, [job for row in jobs.values() for job in row]),
        "captured_at": snapshot["captured_at"],
        "window": snapshot["window"],
        "requested_prs": snapshot["requested_prs"],
        "runs_per_branch": dict(
            Counter(
                run["head_branch"] or "(no branch)" for run in runs
            ).most_common()
        ),
        "draft_started_repository_jobs": draft,
        "jobs_with_unknown_pr": unknown,
        "ready_repository_runs": len(ready),
        "ready_failures": failures(
            ready, jobs, lane_index(snapshot["manifest"])
        ),
    }


def markdown(summary):
    rows = ["## CI scheduling", ""]
    for key, value in summary.items():
        if isinstance(value, dict):
            continue
        label = key.replace("_", " ").capitalize()
        rows.append(f"- {label} — {value if value is not None else '—'}")
    rows += ["", "### Ready failures by lane", ""]
    for lane, rate in summary["ready_failures"].items():
        rows.append(
            f"- {lane} — {rate['jobs_failed']}/{rate['jobs']} jobs, "
            f"{rate['runs_failed']}/{rate['runs']} runs"
        )
    rows += ["", "### Runs per branch", ""]
    for branch, count in summary["runs_per_branch"].items():
        rows.append(f"- {html.escape(branch)} — {count}")
    return "\n".join(rows)


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--window", nargs=2, metavar=("START", "END"))
    mode.add_argument("--pr", type=int, nargs="+", metavar="NUMBER")
    mode.add_argument("--offline", action="store_true")
    cli.add_argument("--repo")
    cli.add_argument("--manifest", type=Path, default=MANIFEST)
    cli.add_argument("--snapshot", type=Path, required=True)
    cli.add_argument("--json", type=Path, required=True)
    cli.add_argument("--max-requests", type=int, default=MAX_REQUESTS)
    return cli


def private_output(path):
    return os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
    )


def main():
    cli = parser()
    args = cli.parse_args()
    if not args.offline and (
        not args.repo or not 0 < args.max_requests <= MAX_REQUESTS
    ):
        cli.error(
            f"capture needs --repo and a request cap from 1 to {MAX_REQUESTS}"
        )
    if args.snapshot.resolve() == args.json.resolve():
        cli.error("snapshot and report paths must differ")
    try:
        if not args.offline:
            if args.snapshot.exists():
                raise ValueError("capture snapshot already exists")
            snapshot = capture(Reader(limit=args.max_requests), args)
            with private_output(args.snapshot) as output:
                json.dump(snapshot, output, separators=(",", ":"))
        summary = report(json.loads(args.snapshot.read_text()))
        args.json.write_text(json.dumps(summary, indent=2) + "\n")
        print(markdown(summary))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        cli.exit(1, f"ci-schedule-report: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
