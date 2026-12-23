#!/usr/bin/env python3
"""Measure fix-forward PRs using GitHub metadata and local Git history."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
from unicodedata import category

if __package__ in {None, ""}:
    _checkout = Path(__file__).resolve().parents[3]
    sys.path[:0] = [str(_checkout), str(_checkout / "src")]

from scripts.ci.github.contribution import (
    COMMIT_SHA,
    REPOSITORY,
    regression_references,
)

WEEK = timedelta(days=7)
UTC = timezone.utc
FIX_TITLE = re.compile(r"\b(?:fix|repair|restore)\b", re.IGNORECASE)
HUNK = re.compile(rb"(?m)^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")
BLAME = re.compile(rb"(?m)^([0-9a-f]{40}) \d+ \d+ \d+$")
QUERY_PATH = Path(__file__).with_name("fix_forward_search.graphql")


@dataclass(frozen=True)
class PullRequest:
    number: int
    title: str
    merged_at: datetime
    sha: str
    fixes: set[str]
    fix_candidate: bool


@dataclass(frozen=True)
class Match:
    fix: PullRequest
    source: str
    predecessors: list[PullRequest]


def utc_time(value: str) -> datetime:
    timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC)


def iso_time(value: datetime) -> str:
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def run(*command: str) -> bytes:
    return subprocess.run(command, capture_output=True, check=True).stdout


def pull_requests(pages: list) -> list[PullRequest]:
    results = [page["data"]["search"] for page in pages]
    nodes = [node for result in results for node in result["nodes"]]
    unique = {node["number"] for node in nodes}
    if (
        not results
        or results[-1]["pageInfo"]["hasNextPage"]
        or len(nodes) != len(unique)
        or any(result["issueCount"] != len(nodes) for result in results)
    ):
        raise ValueError(
            "GitHub search incomplete. Retry or use a shorter window."
        )
    prs = []
    for node in nodes:
        sha = (node["mergeCommit"] or {}).get("oid", "")
        if not COMMIT_SHA.fullmatch(sha):
            raise ValueError(f"No merge commit for PR #{node['number']}.")
        labels = node["labels"]["nodes"]
        prs.append(
            PullRequest(
                node["number"],
                node["title"],
                utc_time(node["mergedAt"]),
                sha,
                regression_references(node["body"] or ""),
                bool(FIX_TITLE.search(node["title"]))
                or any(label["name"].casefold() == "bug" for label in labels),
            )
        )
    return prs


def load_pull_requests(
    repository: str, start: datetime, end: datetime
) -> list[PullRequest]:
    lookback = iso_time(start - WEEK)
    query = (
        f"repo:{repository} is:pr is:merged merged:{lookback}..{iso_time(end)}"
    )
    return pull_requests(
        json.loads(
            run(
                "gh",
                "api",
                "graphql",
                "--paginate",
                "--slurp",
                "-F",
                f"query=@{QUERY_PATH}",
                "-f",
                f"filter={query}",
            )
        )
    )


def old_paths(raw: bytes) -> Iterator[tuple[bytes, str]]:
    fields = iter(raw.split(b"\0"))
    for metadata in fields:
        path = os.fsdecode(next(fields))
        if metadata.rsplit(b" ", 1)[1].startswith(b"R"):
            next(fields)
        yield metadata.split(b" ", 1)[0], path


def blamed_commits(sha: str) -> set[str]:
    base = f"{sha}^1"
    diff = run(
        "git",
        "diff",
        "--raw",
        "-z",
        "--patch",
        "--unified=0",
        "--find-renames",
        "--diff-filter=DMR",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--no-relative",
        base,
        sha,
        "--",
    )
    if not diff:
        return set()
    raw, _, patch = diff.partition(b"\0\0")
    files = list(old_paths(raw))
    patches = re.split(rb"(?m)^diff --git ", patch)[1:]
    if len(files) != len(patches):
        raise ValueError(f"Cannot pair paths with patches for {sha}.")
    blamed = set()
    for index, (mode, path) in enumerate(files):
        ranges = [
            arg
            for start, count in HUNK.findall(patches[index])
            if count != b"0"
            for arg in ("-L", f"{int(start)},+{int(count or b'1')}")
        ]
        if mode.startswith(b":100") and ranges:
            blame = run(
                "git",
                "-c",
                "blame.ignoreRevsFile=",
                "blame",
                "--root",
                "--first-parent",
                "--incremental",
                *ranges,
                base,
                "--",
                path,
            )
            blamed.update(oid.decode("ascii") for oid in BLAME.findall(blame))
    return blamed


def measure(
    prs: list[PullRequest],
    start: datetime,
    end: datetime,
    blame: Callable[[str], set[str]],
) -> tuple[list[PullRequest], list[Match]]:
    merged = sorted(
        (pr for pr in prs if start <= pr.merged_at < end),
        key=lambda pr: (pr.merged_at, pr.number),
    )
    matches = []
    for fix in merged:
        recent = [
            pr
            for pr in prs
            if timedelta(0) < fix.merged_at - pr.merged_at <= WEEK
        ]
        if fix.fixes:
            source = "Recorded"
            predecessors = [pr for pr in recent if str(pr.number) in fix.fixes]
        elif fix.fix_candidate and recent:
            source = "Heuristic"
            shas = blame(fix.sha)
            predecessors = [pr for pr in recent if pr.sha in shas]
        else:
            continue
        if predecessors:
            predecessors.sort(key=lambda pr: pr.number)
            matches.append(Match(fix, source, predecessors))
    return merged, matches


def unicode_escape(char: str) -> str:
    if ord(char) > 0xFFFF:
        return json.dumps(char)[1:-1]
    return f"\\u{ord(char):04x}"


def pr_cell(pr: PullRequest) -> str:
    title = re.sub(r"([\\|`*_\[\]#])", r"\\\1", escape(pr.title))
    title = "".join(
        unicode_escape(char)
        if category(char).startswith(("C", "Zl", "Zp"))
        else char
        for char in title
    )
    return f"#{pr.number} {title}"


def print_report(merged: list[PullRequest], matches: list[Match]) -> None:
    recorded = sum(match.source == "Recorded" for match in matches)
    heuristic = len(matches) - recorded
    rate = f"{len(matches) / len(merged):.2%}" if merged else "n/a"
    print("| Merged PRs | Recorded | Heuristic | Fix-forward rate |")
    print("| ---: | ---: | ---: | ---: |")
    print(f"| {len(merged)} | {recorded} | {heuristic} | {rate} |")
    print("\n| Source | Fix PR | Predecessor PR |\n| --- | --- | --- |")
    for match in matches:
        predecessors = "<br>".join(map(pr_cell, match.predecessors))
        print(f"| {match.source} | {pr_cell(match.fix)} | {predecessors} |")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default="ThreeMonth03/depositarAI")
    parser.add_argument("--start", type=utc_time, help="Inclusive UTC start")
    parser.add_argument("--end", type=utc_time, help="Exclusive UTC boundary")
    parser.add_argument(
        "--list-merged", action="store_true", help="List all PRs"
    )
    args = parser.parse_args(argv)
    end = args.end or datetime.now(UTC).replace(microsecond=0)
    start = args.start or end - WEEK
    if start >= end or not REPOSITORY.fullmatch(args.repo):
        parser.error("Expected start before end and --repo as OWNER/REPO.")
    try:
        prs = load_pull_requests(args.repo, start, end)
        merged, matches = measure(prs, start, end, blamed_commits)
    except subprocess.CalledProcessError as error:
        parser.exit(1, error.stderr.decode(errors="replace"))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Cannot measure fix-forward rate: {error}\n")
    print(f"UTC window [{iso_time(start)}, {iso_time(end)})\n")
    print_report(merged, matches)
    if args.list_merged:
        print("\n| All merged PRs |\n| --- |")
        for pr in merged:
            print(f"| {pr_cell(pr)} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
