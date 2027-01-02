"""Describe the finished site with the same facts as Data and privacy.

An operator must check the names, addresses and limits, so the text shows
them. It never shows a password, key or token.
"""

import math
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from depositarai.operations.deployment import storage
from depositarai.operations.deployment.page import read_page
from depositarai.operations.deployment.public_entry import quota
from depositarai.operations.deployment.public_entry.policy import EntryQuotas
from depositarai.operations.deployment.refresh import reader
from depositarai.operations.deployment.refresh.record import start_on
from depositarai.operations.deployment.refresh.timing import start_time
from depositarai.operations.deployment.release import capacity, settings
from depositarai.operations.deployment.release.commands import (
    _deployments,
    _template,
)
from depositarai.website_backend.visitor_data import (
    RecordSettings,
    read_features,
    read_services,
)

from . import inputs, models

IGNORED_SUMMARY = "models.summary has no effect without the reranker."


def _environment(row: Mapping[str, Any]) -> dict[str, str]:
    [container] = _template(row)["spec"]["containers"]
    return {item["name"]: item["value"] for item in container["env"]}


def _questions(
    api: Mapping[str, str],
    providers: Mapping[str, str | None],
    summaries: bool,
):
    if not providers:
        return ['"Data and privacy" can\'t say who receives the questions.']
    models = {
        role: name or f"your {'subject' if role == 'scope' else role} model"
        for role, name in providers.items()
    }
    answer = models["answer"]
    lines = [f"Each question goes in full to {answer.removesuffix('.')}."]
    if api.get("SEARCH_API_SCOPE_USE") == "answer":
        lines.append("The same model checks whether it asks for data.")
    else:
        subject = models["scope"]
        lines.append(f"It also goes to {subject}, which checks the subject.")
    if api.get("SEARCH_API_QUESTION_API"):
        lines.append(
            "Your question model plans a first search, but no follow-up."
        )
    if summaries:
        summary = models.get("summary", answer).removesuffix(".")
        lines.append(f"The AI summary comes from {summary}.")
    return lines


def _names(values: Mapping[str, Any]):
    """Return the names and addresses that visitors will read."""
    page = read_page(values)
    english, chinese = page["name"]["en"], page["name"]["zh"]
    both = english if english == chinese else f"{english} ({chinese})"
    operator = values.get("operator", {})
    contact = "nobody as the operator"
    if operator.get("name"):
        contact = f"{operator['name']}, {operator['email']}"
    return [
        f"The page has the title {page['title']}.",
        f"The site searches {both} at {page['address']}.",
        f'"Data and privacy" names {contact}.',
    ]


def _access(deployments: Mapping[str, Any]):
    if "office-origin" not in deployments:
        return "Only this machine can open it."
    pod = _template(deployments["office-origin"])["spec"]
    if any(
        port.get("hostPort")
        for container in pod["containers"]
        for port in container.get("ports", ())
    ):
        return "Visitors can open it through the machine in front."
    return "Test listener only. Use local port-forward."


def _limits(limits: EntryQuotas):
    windows = [quota.rule_window(limits, rule) for rule in quota.TURN_RULES]
    windows += [limits.session_window_seconds] * len(quota.SESSION_CEILINGS)
    lines = ["Limits per visitor, network and site, in that order."]
    for mode, caps in (
        ("Normal", vars(limits)),
        ("Tightened", limits.tightened_quotas),
    ):
        if not caps:
            continue
        counts = [
            f"{caps[key]} / {seconds} s"
            for key, seconds in zip(quota.CEILINGS, windows, strict=True)
        ]
        lines.append(f"{mode} searches: " + ", ".join(counts[:3]))
        lines.append(f"{mode} new conversations: " + ", ".join(counts[3:]))
    return lines


def _cards(place: models.Place):
    if not place.runtime:
        return "the CPU"
    if not place.cards:
        some = "a card" if place.count == 1 else f"{place.count} cards"
        return f"{some} that Kubernetes chooses"
    if place.cards == "all":
        return "all cards"
    some = "cards" if "," in place.cards else "card"
    return f"{some} {place.cards.replace(',', ' and ')}"


def _models(rows: Sequence[Mapping[str, Any]]):
    """Say which card each model gets that runs here, and which ones share."""
    names = {
        "answer": "the answer model",
        "scope": "the subject check",
        "question": "the question model",
        "reranker": "the reranker",
        "embedding": "the embedding model",
    }
    places = [*models.places(rows)]
    where = [f"{names[place.role]} on {_cards(place)}" for place in places]
    lines = [f"On this machine: {', '.join(where)}."]
    # Two copies of the reranker have two places.
    chosen = [
        (names[place.role], place.cards.split(","))
        for place in places
        if place.runtime and place.cards
    ]
    named = {card for _, cards in chosen for card in cards}
    if any(card.isdigit() for card in named) and any(
        card.startswith("GPU-") for card in named
    ):
        lines.append(
            "The preview cannot tell if a number and a UUID name one card."
        )
    for card in sorted(named):
        users = [name for name, cards in chosen if {card, "all"} & {*cards}]
        if len(users) > 1:
            some = "all cards" if card == "all" else f"card {card}"
            lines.append(
                f"On {some}, {' and '.join(users)} share the memory. "
                "Check that it is enough."
            )
    return lines


def _refresh(refresh: Mapping[str, Any]):
    if refresh["enabled"]:
        start = start_on(
            datetime.now(timezone.utc).date(), start_time(refresh)
        )
        return [
            f"The catalog is updated every day at {start:%H:%M} UTC, which "
            f"is {start.astimezone():%H:%M} on this machine.",
            "Withdrawn datasets are removed every hour.",
        ]
    return [
        "Nothing updates the catalog by itself.",
        "You must remove withdrawn datasets by hand."
        if refresh.get("withdrawals") == "manual"
        else "Nothing removes withdrawn datasets by itself.",
    ]


def _requests(rows: Sequence[Mapping[str, Any]], refresh: Mapping[str, Any]):
    """Count each running Pod and the extra Pods during the refresh."""
    pods = {
        row["metadata"]["name"]: row["spec"]
        for row in rows
        if row["kind"] in ("Deployment", "StatefulSet")
    }
    counts = {name: spec["replicas"] for name, spec in pods.items()}
    requests = {
        name: capacity.pod_requests(spec["template"]["spec"])
        for name, spec in pods.items()
    }

    def total():
        cpu = sum(
            counts[name] * amount[0] for name, amount in requests.items()
        )
        memory = sum(
            counts[name] * amount[1] for name, amount in requests.items()
        )
        return f"{cpu} mCPU, {math.ceil(memory / capacity.MIB)} MiB"

    lines = [f"Running Pods request {total()}."]
    if refresh["enabled"]:
        counts["conversation-api"] += 1
        if reader.limits(refresh).per_night:
            counts[reader.NAME] += 1
        lines.append(f"With the nightly refresh: {total()}.")
    cores = os.cpu_count()
    pages = os.sysconf("SC_PHYS_PAGES")
    size = os.sysconf("SC_PAGE_SIZE")
    if cores and pages > 0 and size > 0:
        memory = pages * size // capacity.MIB
        lines.append(f"This machine has {cores} cores and {memory} MiB.")
    lines.append("Leave room for k3s and the operating system.")
    return lines


def _same_disk(folder: Path, store: Path):
    try:
        return folder.stat().st_dev == store.stat().st_dev
    except OSError:
        return False


def _disk(values: Mapping[str, Any]):
    folder = Path(values["storage"]["folder"])
    required = inputs.required_install_bytes(folder, values["models"])
    beside = inputs.bytes_before_images(folder, values["models"])
    size = math.ceil(required / 10**9)
    lines = [f"The first install needs {size} GB free for {folder}."]
    try:
        available = shutil.disk_usage(folder).free
    except OSError:
        lines.append(
            "This folder can't be measured here. "
            "Make it on the machine of the site and check again."
        )
    else:
        lines.append(f"Its disk has {available / 10**9:.2f} GB free.")
    store = storage.reachable_image_store()
    if _same_disk(folder, store):
        lines.append("The images come to the same disk.")
    else:
        beside = 0
    command = [
        sys.executable,
        "-I",
        "-B",
        inputs.ROOT / "scripts/operations/image-filesystem.py",
        "preview",
        f"--beside={beside}",
        store,
    ]
    result = subprocess.run(
        command, capture_output=True, check=True, timeout=10
    )
    lines.extend(result.stdout.decode().splitlines())
    return lines


def describe(
    rows: Sequence[Mapping[str, Any]],
    *,
    values: Mapping[str, Any],
    overrides: set[str],
    ignored_summary: bool,
):
    """Use the final render for the site and the host's choice of timers."""
    deployments = _deployments(rows)
    web = _environment(deployments["web"])
    api = _environment(deployments["conversation-api"])
    features = read_features(web).get("features", {})
    summaries = features.get("ai_summary", True)
    lines = [
        *_names(values),
        _access(deployments),
    ]
    if "office-origin" in deployments:
        policy = settings.validate_entry_policy(values.get("entryPolicy", {}))
        lines.extend(_limits(policy["quotas"]))
    elif values.get("entryPolicy"):
        lines.append(
            "Without a listener, the limits in entryPolicy have no effect."
        )
    if features.get("literal_search"):
        lines.append("It works without a language model.")
    else:
        providers = read_services(web).get("ai_services", {})
        lines += _questions(api, providers, summaries)
    if not summaries:
        lines.append("There is no AI summary.")
    if api["SEARCH_API_RERANK_ENABLED"] != "1":
        lines.append("Without the reranker, the index alone sorts results.")
    if ignored_summary:
        lines.append(IGNORED_SUMMARY)
    lines.extend(_models(rows))
    folder = Path(values["storage"]["folder"])
    if missing := models.missing_files(folder, rows):
        lines.append(missing)
    lines.extend(_refresh(values["refresh"]))
    records = RecordSettings.from_environment(web)
    logs = "logs" if records.monitoring else "no logs"
    if overrides:
        flows = ", ".join(sorted(overrides))
        lines.append(f"Your flow.yaml replaces our search steps for: {flows}.")
    lines += [
        f'"Data and privacy" says that monitoring keeps {logs}.',
    ]
    if records.addresses:
        lines.append("It also says that the logs contain IP addresses.")
    lines += [
        "",
        *_requests(rows, values["refresh"]),
        *_disk(values),
        "The installation also checks the cluster, the cards, the disk and "
        "the models.",
    ]
    return "\n".join(lines)
