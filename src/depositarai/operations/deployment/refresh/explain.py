"""Explain one dataset's place in a new search on the running site."""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.catalog.query import MAX_QUERY_CHARS
from depositarai.serialization import strict_json

from .cluster import APIStatusError, Cluster

# Only these words and bounded numbers from the API may reach the terminal.
_ADVICE = {
    "missing": "Missing from catalog. Check the name or wait for tonight.",
    "ambiguous": "Ambiguous name. Use the dataset ID.",
    "withdrawn": "Withdrawn. Check the source and the withdrawal list.",
    "condition": "Excluded by {field}. Check the publisher's metadata.",
    "version": "Excluded by version. Check the requested version.",
    "no_search": "No search ran. Check the question.",
    "unavailable": "Search unavailable. Try again later.",
    "no_hit": "No hit. Ask the publisher to check the title and description.",
    "exact": "Exact match missed the candidate cut. No change needed.",
    "candidate": "Below the candidate cut. No change needed.",
    "ranking": "Below the ranking cut. No change needed.",
    "newest": "Outside the newest results. Narrow the search.",
    "page": "Beyond the page. Try Load more results.",
    "shown": "Shown. No change needed.",
    "unconfirmed": "Unconfirmed. Check the publisher's metadata.",
    "weaker": "Weaker match. Show weaker matches.",
    "folded": "Folded into another card. Open the duplicates.",
}
_FIELDS = {*CATALOG_FIELDS, "time", "place", "formats", "extensions"}


def _position(report: dict[str, Any]):
    rank, limit = report.get("rank"), report.get("limit")
    if limit is None and rank is None:
        return ""
    if type(limit) is not int or not 1 <= limit <= 9999:
        raise ValueError
    if rank is None:
        return f"Limit {limit}. "
    if type(rank) is not int or not 1 <= rank <= 9999:
        raise ValueError
    if report["reason"] == "candidate":
        return f"Best hit {rank}, candidate limit {limit}. "
    return f"Rank {rank}, limit {limit}. "


def _message(report: dict[str, Any]):
    reason = report["reason"]
    field = report.get("condition")
    if reason == "condition" and field not in _FIELDS:
        raise ValueError
    prefix = ""
    if report.get("plain") is True:
        prefix = "Plain search. "
    elif report.get("fallback") is True:
        prefix = "Reranking failed. "
    return prefix + _position(report) + _ADVICE[reason].format(field=field)


def _arguments():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("config", type=Path, help="refresh-settings.json")
    parser.add_argument(
        "--question", required=True, help="question, or - to read one line"
    )
    parser.add_argument("--dataset", required=True, help="name, ID or title")
    parser.add_argument("--top-k", type=int, help="number of cards")
    return parser.parse_args()


def main():
    args = _arguments()
    try:
        config = strict_json(args.config.read_bytes())
        question = args.question
        if question == "-":
            question = sys.stdin.readline(MAX_QUERY_CHARS + 1).rstrip("\r\n")
        payload = {"query": question, "dataset": args.dataset}
        if args.top_k is not None:
            payload["top_k"] = args.top_k
        report = Cluster(config, time.monotonic() + 165).explain_search(
            payload
        )
        print(_message(report))
        return int(report["reason"] in {"ambiguous", "unavailable"})
    except APIStatusError as error:
        if error.http_status == 429:
            print("The site is busy. Try again later.")
            return 1
        if error.http_status == 422:
            print("Check the question, dataset and number of cards.")
            return 2
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ):
        pass
    print("Could not check the search. Check the settings and the search API.")
    return 1
