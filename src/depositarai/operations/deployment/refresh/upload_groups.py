"""List groups of uploads that may be advertising, for the operator.

We measured gpt-oss 20B with the prompt and the schema in the JSON file beside
this program, and with these groups and texts. After a change, measure again.
"""

import json
import re
import time
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from subprocess import SubprocessError
from typing import Any

from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.public_values import public_value
from depositarai.conditions.fact_question import MAX_TOKENS
from depositarai.model_policy import ANSWER_MODEL, ANSWER_MODEL_DIGEST
from depositarai.serialization import strict_json
from depositarai.site import SITE

from .file_problems import READ_ERRORS
from .find_facts import GAP_SECONDS, connect, is_loaded, site_api

MIN_DATASETS = 3
PERIOD = timedelta(days=30)
# Chinese text often follows a link without a space.
_WEBSITE = re.compile(
    r"https?://(?:[^\s/@]*@)?(?:www\d*\.)?([\w-]+(?:\.[\w-]+)+)", re.ASCII
)
_MEASURED = strict_json(Path(__file__).with_suffix(".json").read_bytes())
_LABELS = {"advertising": "Maybe advertising", "ordinary": "Looks ordinary"}
_NO_ANSWER = "No answer"


def _websites(bundle: CatalogBundle, dataset: str):
    """Return the outside websites that the texts of a record link to."""
    document, display = bundle.by_id[dataset], bundle.display[dataset]
    texts = [document["title"], document["notes"], display["remarks"]]
    texts.append(display["process_step"])
    for file in display["resources"]:
        texts += [file["name"], file["description"]]
    websites = _WEBSITE.findall(" ".join(texts).lower())
    # The neighbours of data.example.org belong to the site, too.
    own = re.sub(r"^data\.(?=.*\.)", "", _WEBSITE.findall(SITE.address)[0])
    return {name for name in websites if not f".{name}".endswith(f".{own}")}


def _groups(bundle: CatalogBundle, datasets: Iterable[str]):
    """Return the datasets and the websites of each group, largest first."""
    linked = defaultdict(list)
    for dataset in datasets:
        row = bundle.by_id[dataset]
        with suppress(ValueError):  # Without a date, it is in no group.
            day = datetime.fromisoformat(row["metadata_created"][:19])
            for website in _websites(bundle, dataset):
                linked[row["organization_id"], website].append((day, dataset))
    groups = defaultdict(list)
    for (_, website), rows in linked.items():
        for group in _bursts(sorted(rows)):
            if len(group) >= MIN_DATASETS:
                groups[group].append(website)
    found = [(group, sorted(names)) for group, names in groups.items()]
    return sorted(found, key=lambda row: (-len(row[0]), row[1]))


def _bursts(rows: list[tuple[datetime, str]]):
    """Take out the most datasets within the period, again and again."""
    while rows:
        times = [created for created, _ in rows]
        ends = [bisect_right(times, created + PERIOD) for created in times]
        start = max(range(len(rows)), key=lambda i: ends[i] - i)
        yield tuple(dataset for _, dataset in rows[start : ends[start]])
        del rows[start : ends[start]]


def _question(bundle: CatalogBundle, group: Sequence[str], names: list[str]):
    rows = [bundle.by_id[dataset] for dataset in group]
    shown = []
    for row in rows[:12]:
        text = row["notes"] or bundle.display[row["dataset_id"]]["remarks"]
        shown.append({"title": row["title"][:200], "description": text[:500]})
    days = [rows[i]["metadata_created"][:10] for i in (0, -1)]
    return {
        "website": ", ".join(names),
        "publisher": rows[0]["organization_title"]
        or rows[0]["organization_name"],
        "number_of_records": len(rows),
        "uploaded": " to ".join(days),
        "records": shown,
    }


def _ask(config: Mapping[str, Any], questions: Iterable[Mapping[str, Any]]):
    """Return a label for each question asked, and why there were no more."""
    labels: list[str] = []
    try:
        client = connect(*site_api(config), ANSWER_MODEL, ANSWER_MODEL_DIGEST)
        if isinstance(client, str):
            return labels, client
        for question in questions:
            time.sleep(GAP_SECONDS)  # A visitor who waits gets the model now.
            # Loading it would take the cards from the program find-facts.
            if not is_loaded(client, ANSWER_MODEL_DIGEST):
                return labels, f"{ANSWER_MODEL} isn't on the cards now"
            labels.append(_NO_ANSWER)
            query = json.dumps(question, ensure_ascii=False)
            # A damaged reply can raise each of these errors.
            with suppress(AttributeError, LookupError, TypeError, ValueError):
                reply = client.generate(
                    query=query, **_MEASURED, max_tokens=MAX_TOKENS
                )
                if reply["status"] == "ok":
                    answer = json.loads(reply["visible_output"])
                    labels[-1] = _LABELS[answer["verdict"]]
    except (*READ_ERRORS, SubprocessError):
        return labels, "the Pod answer-model doesn't answer"
    return labels, ""


def show(config: Mapping[str, Any], bundle: CatalogBundle, ids: Iterable[str]):
    """Print the groups. Return 1 if the model answered no question."""
    groups = _groups(bundle, ids)
    if not groups:
        print("No group found.")
        return 0
    questions = [_question(bundle, *group) for group in groups]
    labels, why = _ask(config, questions)
    if why:
        print(f"No answer, because {why}.")
    filled = labels + [_NO_ANSWER] * len(groups)
    for (group, _), about, label in zip(groups, questions, filled):
        owner = about["publisher"] or "no organisation"
        line = f"{label}: {about['website']}, {len(group)} datasets, {owner}"
        print(public_value(line) + f", {about['uploaded']}")
        for dataset in group if label != _LABELS["ordinary"] else ():
            row = bundle.by_id[dataset]
            print(f"  {row['url']}  {public_value(row['title'])}")
    return int(set(labels) == {_NO_ANSWER})
