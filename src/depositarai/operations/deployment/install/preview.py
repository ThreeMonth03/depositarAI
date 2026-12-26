"""Describe the finished site with the same facts as Data and privacy."""

from collections.abc import Mapping, Sequence
from typing import Any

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


def describe(
    rows: Sequence[Mapping[str, Any]],
    *,
    overrides: set[str],
    refresh: bool,
    ignored_summary: bool,
):
    """Use the final render for the site and the host's choice of timers."""
    deployments = _deployments(rows)
    web = _environment(deployments["web"])
    api = _environment(deployments["conversation-api"])
    features = read_features(web).get("features", {})
    source = web.get("DEPOSITAR_SITE")
    catalog = read_site(source.encode()) if source else BUILT_IN
    entry = features.get("public_entry", True)
    summaries = features.get("ai_summary", True)
    lines = [
        f"The site searches the catalog at {catalog.address}.",
        "Visitors can open it." if entry else "Only this machine can open it.",
    ]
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
    if refresh:
        lines += [
            "The catalog is updated every night.",
            "Withdrawn datasets are removed every hour.",
        ]
    else:
        lines += [
            "Nothing updates the catalog by itself.",
            "Nothing removes withdrawn datasets by itself.",
        ]
    logs = "logs"
    if not RecordSettings.from_environment(web).monitoring:
        logs = "no logs"
    lines.append(
        "Lists: "
        + ", ".join(
            f"{name} ({'flow.yaml' if name in overrides else 'built-in'})"
            for name in ("message", "literal", "summary")
        )
        + "."
    )
    lines += [
        f'"Data and privacy" says that monitoring keeps {logs}.',
        "",
        "This looked only at the settings. The installation also needs the",
        "cluster, room on the disk and the models.",
    ]
    return "\n".join(lines)
