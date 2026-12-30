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
from depositarai.catalog.search_terms import search_terms
from depositarai.serialization import strict_json

from .cluster import APIStatusError, Cluster

_NEW_SEARCH = (
    "This searches anew, with today's date in the time zone of the site and "
    "without earlier filters. If the visitor had others, write them into the "
    "question."
)
# Only fixed advice, bounded numbers and individual search terms may print.
_ADVICE = {
    "missing": "Missing from catalog. Check the name or wait for tonight.",
    "ambiguous": "Ambiguous name. Use the dataset ID.",
    "withdrawn": "Withdrawn. Check the source and the withdrawal list.",
    "condition": "Excluded by {field}. Check the publisher's metadata.",
    "version": "Excluded by version. Check the requested version.",
    "no_search": "No search ran.",
    "unavailable": "Search unavailable. Try again later.",
    "no_hit": "No hit. Check the search words and the description.",
    "no_words": "No words in common. Check the title and description.",
    "list_cut": "Below the list cut. Check the title and description.",
    "vector_failed": (
        "No hit by words, and the search by meaning failed. "
        "Check the embedding model and try again."
    ),
    "exact": "Exact match missed the candidate cut. No change needed.",
    "candidate": "The joined list was full.",
    "ranking": "Other datasets ranked higher.",
    "newest": "Outside the newest results. Narrow the search.",
    "page": "Beyond the page. Try Show more results.",
    "shown": "Shown. No change needed.",
    "unconfirmed": "Unconfirmed. Check the publisher's metadata.",
    "weaker": "Weaker match. Show weaker matches.",
    "folded": "Folded into another card. Open the duplicates.",
}
# Why there was no search, by the reason that the log also gives
_WITHOUT_SEARCH = {
    "off_topic": "The site saw no question about data.",
    "unsafe": "The site refused the question.",
    "distress": "The site showed where to get help.",
    "missing_topic": "The site asked for a subject.",
    "file_contents_unavailable": "The site can't look up values in files.",
    "catalog_count": "The site counted datasets.",
    "catalog_metadata": "The site answered about one dataset.",
    "catalog_reference": "The site asked which dataset is meant.",
    "agent_answer": "An agent answered.",
}
_FIELDS = {*CATALOG_FIELDS, "time", "place", "formats", "extensions"}


def _number(value: Any):
    if type(value) is not int or not 1 <= value <= 9999:
        raise ValueError
    return value


def _words(words: list[str]):
    if not isinstance(words, list) or any(
        not isinstance(word, str) or word not in search_terms(word)
        for word in words
    ):
        raise ValueError
    return " ".join(words) or "none"


def _form(row: dict[str, Any]):
    name = {
        "original": "Original words",
        "translation": "Translation",
        "synonym": "Synonym",
    }[row["form"]]
    # The first sentence names the loss, and the advice stands above.
    loss = _ADVICE[row["reason"]].split(". ")[0].rstrip(".")
    words, matched = _words(row["words"]), _words(row["matched"])
    ranks = [
        str(_number(value)) if value is not None else "none"
        for value in (row["bm25"], row["vector"])
    ]
    return (
        f"{name}: {loss}\n"
        f"  searched for: {words}\n"
        f"  of these in the record: {matched}\n"
        f"  rank by words {ranks[0]}, by meaning {ranks[1]}"
    )


def _message(report: dict[str, Any]):
    reason = report["reason"]
    field = report.get("condition")
    if reason == "condition" and field not in _FIELDS:
        raise ValueError
    outcome = report.get("outcome")
    if reason == "no_search" and outcome in _WITHOUT_SEARCH:
        why = _WITHOUT_SEARCH[outcome]
        if outcome == "catalog_count" and report.get("status") != "ok":
            why = "The site couldn't count this and asked for other words."
        return f"No search ran ({outcome}). {why}"
    prefix = ""
    if outcome == "catalog_count":
        prefix = _WITHOUT_SEARCH[outcome] + " "
    elif report.get("plain") is True:
        prefix = "Plain search. "
    elif report.get("fallback") is True:
        prefix = "Reranking failed. "
    lines = [prefix + _ADVICE[reason].format(field=field)]
    if (rank := report.get("rank")) is not None:
        lines.append(
            f"Rank {_number(rank)}, limit {_number(report['limit'])}."
        )
    if forms := report.get("forms"):
        lines.append(
            f"Each list gives its first {_number(report['list_limit'])} "
            f"to a joined list of {_number(report['joined_limit'])}. "
            f"This command read {_number(report['checked'])}."
        )
        joined = report.get("joined_rank")
        if joined is not None and joined != rank:
            lines.append(f"Rank in the joined list {_number(joined)}.")
        lines.extend(map(_form, forms))
    return "\n".join(lines)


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
    # Say it before somebody types the question.
    print(_NEW_SEARCH, flush=True)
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
