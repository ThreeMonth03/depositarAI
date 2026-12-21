"""Create or refresh the repository's weekly exception review Issue."""

import argparse
import json
import os
import re
import subprocess
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from scripts.ci.exception_lifecycle import collect
from scripts.ci.exception_registry import DEBT, ROOT, Repository

TITLE = "Weekly exception review"
MARKER = "<!-- depositarai-exception-review -->"
COUNTS = re.compile(r"(?m)^<!-- exception-counts (\{[^\n]+\}) -->$")
BOT = "github-actions[bot]"
TOKEN = re.compile(r"gh[pousr]_[A-Za-z0-9]+|github_pat_[A-Za-z0-9_]+")
TOKEN_ENV = (
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN",
)
STDERR_LIMIT = 300


def previous_counts(body):
    match = COUNTS.search(body)
    if match:
        return json.loads(match[1])
    return {}


def section(lines, heading, bullets):
    lines.extend(("", f"## {heading}", ""))
    lines.extend(bullets or ["None."])


def render(values, issue_states, previous, today):
    lines = [MARKER, f"Exception review for {today.isoformat()} (UTC)."]
    due = []
    closed = []
    debt = {}
    for source, rows in values.values():
        closed_rows = {}
        for row in rows:
            reference = f"`{source.name}` {row.key} (#{row.issue})"
            if row.expires and row.expires <= today + timedelta(days=14):
                due.append((row.expires, f"- {row.expires} · {reference}"))
            if issue_states[row.issue] == "closed":
                closed_rows.setdefault(row.issue, []).append(row)
        for issue, affected in sorted(closed_rows.items()):
            count = sum(row.count for row in affected)
            closed.append(
                f"- `{source.name}` · {count} tracked entries "
                f"in closed #{issue}"
            )
            if any(row.expires for row in affected):
                closed.extend(f"  - {row.key}" for row in affected)
        if source.kind == DEBT:
            debt[source.name] = sum(row.count for row in rows)
    section(
        lines,
        "Expired or due within 14 days",
        [item for _, item in sorted(due)],
    )
    section(lines, "Closed tracking Issues", closed)
    section(
        lines,
        "Debt baselines",
        [
            f"- `{name}` · {count} ({trend(count, previous.get(name))})"
            for name, count in sorted(debt.items())
        ],
    )
    lines.extend(
        ("", f"<!-- exception-counts {json.dumps(debt, sort_keys=True)} -->")
    )
    return "\n".join(lines) + "\n"


def trend(current, previous):
    if type(previous) is not int:
        return "first measurement"
    return f"{current - previous:+d} since last report"


def stderr_excerpt(stderr):
    tokens = filter(None, (os.environ.get(name) for name in TOKEN_ENV))
    for token in sorted(tokens, key=len, reverse=True):
        stderr = stderr.replace(token, "[redacted]")
    excerpt = " ".join(TOKEN.sub("[redacted]", stderr).split())
    if len(excerpt) > STDERR_LIMIT:
        return excerpt[: STDERR_LIMIT - 3] + "..."
    return excerpt or "no stderr"


def gh_stdout(*args, payload=None):
    command = ["gh", "api", *args]
    if payload is not None:
        command.extend(("--input", "-"))
    response = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
        input=json.dumps(payload) if payload is not None else None,
    )
    if response.returncode:
        detail = stderr_excerpt(response.stderr)
        raise RuntimeError(f"gh api exited {response.returncode}: {detail}")
    return response.stdout


def github(*args, payload=None):
    return json.loads(gh_stdout(*args, payload=payload))


def github_pages(endpoint):
    # jq prints each page on its own line on gh 2.45.
    output = gh_stdout(endpoint, "--paginate", "--jq", ".")
    return [json.loads(line) for line in output.split("\n") if line.strip()]


def rolling_issue(pages):
    matches = [
        row
        for page in pages
        for row in page
        if "pull_request" not in row
        and row["user"]["login"] == BOT
        and (row.get("body") or "").startswith(MARKER + "\n")
    ]
    if len(matches) > 1:
        raise ValueError("Resolve duplicate rolling exception Issues")
    return matches[0] if matches else None


def issue_change(current, body):
    if current is None:
        return "POST", "", {"title": TITLE, "body": body}
    return "PATCH", f"/{current['number']}", {"body": body, "state": "open"}


def tracking_issues(values):
    return {row.issue for _, rows in values.values() for row in rows}


def fixture_report(values, fixture_path, today):
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    current = rolling_issue(fixture["issue_pages"])
    states = {
        int(key): row["state"] for key, row in fixture["tracking"].items()
    }
    missing = tracking_issues(values) - states.keys()
    if missing:
        numbers = ", ".join(f"#{number}" for number in sorted(missing))
        raise SystemExit(
            f"Add recorded tracking Issues to --fixture: {numbers}"
        )
    previous = previous_counts(current["body"]) if current else {}
    return render(values, states, previous, today)


def publish(values, today, repo):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo, flags=re.ASCII):
        raise ValueError("Expected a GitHub repository in owner/name form")
    endpoint = f"repos/{repo}/issues"
    pages = github_pages(
        f"{endpoint}?state=all&creator=github-actions%5Bbot%5D&per_page=100"
    )
    current = rolling_issue(pages)
    previous = previous_counts(current["body"]) if current else {}
    tracking = sorted(tracking_issues(values))
    states = {
        number: github(f"{endpoint}/{number}")["state"] for number in tracking
    }
    body = render(values, states, previous, today)
    method, suffix, payload = issue_change(current, body)
    result = github("--method", method, endpoint + suffix, payload=payload)
    print(f"Refreshed exception review Issue #{result['number']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fixture",
        type=Path,
        help="render offline from recorded issue responses",
    )
    parser.add_argument(
        "--fixture-root",
        type=Path,
        help="read the tracked registry from a fixture Git checkout",
    )
    parser.add_argument("--date", type=date.fromisoformat)
    args = parser.parse_args()
    if args.fixture_root and not args.fixture:
        parser.error("--fixture-root requires --fixture")
    today = args.date or datetime.now(UTC).date()
    root = args.fixture_root or ROOT
    values, errors = collect(Repository(root), today, strict=False)
    if errors:
        raise SystemExit("\n".join(errors))
    if args.fixture:
        print(fixture_report(values, args.fixture, today), end="")
    else:
        publish(values, today, os.environ["GITHUB_REPOSITORY"])


if __name__ == "__main__":
    main()
