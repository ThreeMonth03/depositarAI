"""Prepare the answer model, and test each service of the settings."""

from collections.abc import Container, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from depositarai.api.shared.model_service import ModelService
from depositarai.model_policy import ANSWER_MODEL, ANSWER_MODEL_DIGEST
from depositarai.operations.models import preparation

from .network import ModelCheck

ROLES = ("answer", "scope", "summary")


def has_summary(roles: Mapping[str, Mapping[str, Any]]):
    return roles.get("reranker", {}).get("enabled", True)


def ignores_summary(roles: Mapping[str, Mapping[str, Any]]):
    return bool(roles.get("summary")) and not has_summary(roles)


def active(roles: Mapping[str, Mapping[str, Any]]):
    """Use only the services the chart connects to the search API."""
    used = dict(roles)
    if ignores_summary(roles):
        del used["summary"]
    return used


def answer_on_card(models: Mapping[str, Mapping[str, Any]]):
    """The chart starts the pinned answer on a card of this machine."""
    answer = models.get("answer")
    return bool(answer) and not answer["address"] and answer["device"] != "cpu"


def local_answer(models: Mapping[str, Mapping[str, Any]]):
    """The chart starts the pinned answer on GPUs without a private scope."""
    return answer_on_card(models) and models["scope"]["use"] == "answer"


def prepare_answer(folder: Path):
    """Resume the verified download into the read-only mount of Ollama."""
    store = folder / "models/api"
    store.mkdir(mode=0o700, exist_ok=True)
    print(f"{ANSWER_MODEL} SHA-256 {ANSWER_MODEL_DIGEST}", flush=True)
    preparation.fetch(store, answer_only=True)


def all_roles(role: str, roles: Mapping[str, Mapping[str, Any]]):
    """Without a model for the summary, the answer model also writes it."""
    if role == "answer" and has_summary(roles) and not roles.get("summary"):
        return [role, "summary"]
    return [role]


def services(roles: Mapping[str, Mapping[str, Any]], keys: Mapping[str, str]):
    """Yield each role that a service has."""
    for role in ROLES:
        model = roles.get(role, {})
        if model.get("api") != "openai":
            continue
        service = ModelService(
            model["address"].rstrip("/"),
            model["model"],
            model.get("effort", ""),
            keys.get(model.get("keySecret", ""), ""),
            model.get("temperature", ""),
        )
        yield role, service


def check(
    roles: Mapping[str, Mapping[str, Any]],
    keys: Mapping[str, str],
    pod: ModelCheck,
    changed: Container[str] = ROLES,
):
    """Test each changed service, through the search API's network."""
    for role, service in services(roles, keys):
        if role not in changed:
            continue
        if role == "answer":
            host = urlsplit(service.address).hostname
            print(f"Each question of a visitor will go to {host}.")
        print(f"Testing the model of {role}.", flush=True)
        if fault := pod.ask(all_roles(role, roles), service):
            if "key" in fault and roles[role].get("keySecret"):
                fault += f" (models.{role}.keySecret)"
            raise ValueError(f"the test of models.{role} failed: {fault}")
