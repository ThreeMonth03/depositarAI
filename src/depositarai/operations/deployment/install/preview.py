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
from pathlib import Path
from typing import Any

from depositarai.operations.deployment.public_entry import quota
from depositarai.operations.deployment.public_entry.policy import EntryQuotas
from depositarai.operations.deployment.refresh import reader
from depositarai.operations.deployment.release import capacity, settings
from depositarai.operations.deployment.release.commands import (
    _deployments,
    _template,
)
from depositarai.site import BUILT_IN, read_site
from depositarai.website_backend.visitor_data import (
    RecordSettings,
    read_features,
    read_services,
)

from . import inputs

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
    if summaries:
        summary = models.get("summary", answer).removesuffix(".")
        lines.append(f"The AI summary comes from {summary}.")
    return lines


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


def _refresh(refresh: Mapping[str, Any]):
    if refresh["enabled"]:
        return [
            "The catalog is updated every night.",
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


def _disk(values: Mapping[str, Any]):
    folder = Path(values["storage"]["folder"])
    try:
        required = inputs.required_install_bytes(folder, values["models"])
    except PermissionError:
        raise ValueError(
            f"Cannot open the site folder {folder}. Check your permissions."
        ) from None
    lines = [f"First install needs {required // 10**9} GB free for the site."]
    try:
        available = shutil.disk_usage(folder).free
    except OSError:
        lines.append("The site folder could not be measured.")
    else:
        lines.append(f"The site disk has {available / 10**9:.2f} GB free.")
    command = [
        sys.executable,
        "-I",
        "-B",
        inputs.ROOT / "scripts/operations/image-filesystem.py",
        "preview",
        inputs.image_store(),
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
    source = web.get("DEPOSITAR_SITE")
    catalog = read_site(source.encode()) if source else BUILT_IN
    summaries = features.get("ai_summary", True)
    lines = [
        f"The site searches the catalog at {catalog.address}.",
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
    lines.extend(_refresh(values["refresh"]))
    logs = "logs"
    if not RecordSettings.from_environment(web).monitoring:
        logs = "no logs"
    lines.append(
        "Search steps, including unused flows: "
        + ", ".join(
            f"{name} ({'flow.yaml' if name in overrides else 'built-in'})"
            for name in ("message", "literal", "summary")
        )
        + "."
    )
    lines += [
        f'"Data and privacy" says that monitoring keeps {logs}.',
        "",
        *_requests(rows, values["refresh"]),
        *_disk(values),
        "The installation also checks the cluster, disk and models.",
    ]
    return "\n".join(lines)
