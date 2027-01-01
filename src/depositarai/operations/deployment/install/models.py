"""Check and prepare the models here, and test each service elsewhere."""

import os
import re
import subprocess
from collections.abc import Callable, Container, Iterator, Mapping, Sequence
from dataclasses import dataclass
from hashlib import file_digest
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from depositarai.api.shared.model_service import CHAT_ROLES, ModelService
from depositarai.catalog import embedding
from depositarai.model_policy import (
    ANSWER_MODEL,
    QUESTION_MODEL,
    QUESTION_WEIGHTS_DIGEST,
    QUESTION_WEIGHTS_URL,
    SCOPE_MODEL,
    SCOPE_WEIGHTS_DIGEST,
    SCOPE_WEIGHTS_URL,
)
from depositarai.operations.deployment.release.commands import (
    _deployments,
    _template,
)
from depositarai.operations.models import model_source, preparation
from depositarai.operations.shared.source_identity import run_captured_command
from depositarai.serialization import strict_json

from .inputs import MODEL_FOLDER, ROOT, download
from .network import ModelCheck

# The models that we chose, and the name of each role in the probe
OURS = {
    "scope": SCOPE_MODEL,
    "answer": ANSWER_MODEL,
    "question": QUESTION_MODEL,
}
PROBES = {"scope": "scope", "answer": "planner", "question": "question"}


def has_summary(roles: Mapping[str, Mapping[str, Any]]):
    return roles.get("reranker", {}).get("enabled", True)


# What the chart calls the program of each model that it starts.
PROGRAMS = {
    "answer-model": "answer",
    "scope-model": "scope",
    "question-model": "question",
    "reranker": "reranker",
    "reranker-2": "reranker",
    "filtered-embedding": "embedding",
}


@dataclass(frozen=True)
class Place:
    """Where the chart starts one model on this machine."""

    role: str
    runtime: str  # the RuntimeClass for the cards, or nothing for the CPU
    cards: str  # the cards as models.….device names them
    count: int  # how many cards Kubernetes chooses otherwise


def places(rows: Sequence[Mapping[str, Any]]) -> Iterator[Place]:
    for name, row in _deployments(rows).items():
        if name not in PROGRAMS:
            continue
        pod = _template(row)["spec"]
        [container] = pod["containers"]
        env = {e["name"]: e.get("value", "") for e in container["env"]}
        yield Place(
            PROGRAMS[name],
            pod.get("runtimeClassName", ""),
            env.get("NVIDIA_VISIBLE_DEVICES", ""),
            container["resources"]["limits"].get("nvidia.com/gpu", 0),
        )


def ignores_summary(roles: Mapping[str, Mapping[str, Any]]):
    return bool(roles.get("summary")) and not has_summary(roles)


def active(roles: Mapping[str, Mapping[str, Any]]):
    """Use only the services the chart connects to the search API."""
    used = dict(roles)
    if ignores_summary(roles):
        del used["summary"]
    return used


def local(models: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Return the roles for which the chart starts our model here."""
    if not models.get("answer"):
        return []
    chosen = {role: models.get(role) or {} for role in OURS}
    if not chosen["question"]:
        del chosen["question"]
    return [
        role
        for role, model in chosen.items()
        if not (model.get("address") or model.get("use"))
    ]


def on_card(models: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Return those of the local roles that run on a card."""
    return [
        role
        for role in local(models)
        if (models.get(role) or {}).get("device") != "cpu"
    ]


def _has_size(path: Path, size: int) -> bool:
    try:
        return path.is_file() and path.stat().st_size == size
    except FileNotFoundError:
        return False


def _files(
    folder: Path, models: Mapping[str, Mapping[str, Any]]
) -> dict[Path, int]:
    """Return the size of each file that the local language models need."""
    store = folder / "models/api"
    sizes = {}
    for role in local(models):
        model = OURS[role]
        raw = preparation.verified_bytes(
            preparation.pinned_manifest(model),
            preparation.pinned_digest(model),
        )
        sizes[store / preparation.manifest_path(model)] = len(raw)
        for name, record in preparation._blob_records(raw):
            sizes[store / name] = record["bytes"]
    return sizes


def missing_bytes(
    folder: Path, models: Mapping[str, Mapping[str, Any]]
) -> int:
    """Allow for every file that the downloads still have to write."""
    return sum(
        size
        for path, size in _files(folder, models).items()
        if not _has_size(path, size)
    )


def _wrong_files(store: Path, model: str, expected: str) -> list[str]:
    """Name each file of a model that is missing or damaged."""
    manifest = preparation.manifest_path(model)
    if not _matches(store / manifest, expected):
        return [manifest]
    raw = (store / manifest).read_bytes()
    return [
        name
        for name, record in preparation._blob_records(raw)
        if not _matches(store / name, record["sha256"])
    ]


def _check_embedding(folder: Path, digest: str):
    """Refuse a model folder that doesn't have the model of the settings."""
    store = folder / MODEL_FOLDER
    if digest == embedding.MODEL_DIGEST and not store.exists():
        # The installation downloads this one.
        return
    wrong = _wrong_files(store, embedding.MODEL, digest)
    _, second = preparation.embedding_manifest_paths(embedding.MODEL)
    if not _matches(store / second, digest):
        wrong.append(second)
    if wrong:
        raise ValueError(
            f"{store} doesn't have the model that "
            "identity.embeddingManifest names. Put it there first, or correct "
            "the setting. See deploy/models/README.md#embedding-model. "
            f"Missing or wrong: {', '.join(wrong)}"
        )


def require_open(*folders: Path, rights: int = os.X_OK):
    """Name the first of these folders that is closed to this account.

    Later, an error names only the last part of a path, or a file is missing.
    """
    for path in folders:
        if path.is_dir() and not os.access(path, rights):
            raise ValueError(
                f"Your account can't open {path}. "
                "It needs the right to read and to enter this folder."
            )


def check_stores(
    folder: Path, models: Mapping[str, Mapping[str, Any]], digest: str
):
    """Check the model files that are there, and the folder for the others.

    :param digest: the SHA-256 of the manifest of the embedding model.
    """
    api = [folder / "models/api"] if local(models) else []
    require_open(folder / "models", folder / MODEL_FOLDER, *api)
    downloads = api or not (folder / MODEL_FOLDER).exists()
    if downloads and (folder / "models").is_dir():
        # The downloads refuse a folder that others can change, but only later.
        with model_source.open_source_root(folder / "models"):
            pass
    _check_embedding(folder, digest)
    # The download keeps a file under its name, and then finds it wrong.
    for path, size in _files(folder, models).items():
        if path.exists() and not _has_size(path, size):
            raise ValueError(
                f"Delete {path}, because its size isn't {size} bytes."
            )


def _matches(path: Path, expected: str) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest() == expected


def missing_files(folder: Path, rows: Sequence[Mapping[str, Any]]) -> str:
    """Check the files before the reranker starts to load them."""
    if all(place.role != "reranker" for place in places(rows)):
        return ""
    models = strict_json(
        (ROOT / "deploy/models/serving-manifest.json").read_bytes()
    )
    [files] = [row["model_files"] for row in models if "model_files" in row]
    place = folder / "models/reranker"
    require_open(place)
    if place.is_dir():
        print("Checking the reranker's files.", flush=True)
    names = [
        f["name"]
        for f in files
        if not _matches(place / f["name"], f["sha256"])
    ]
    if not names:
        return ""
    return (
        f"The reranker's files are missing or damaged in {place}: "
        f"{', '.join(names)}. "
        "See deploy/models/README.md#reranker."
    )


def _listed_cards() -> list[tuple[str, str]]:
    """Return the number and the name of each card in the machine."""
    try:
        result = run_captured_command(("nvidia-smi", "-L"), timeout=60)
        if result.returncode:
            return []
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return []
    return re.findall(
        r"^GPU (\d+): .*\(UUID: (GPU-[\w-]+)\)", result.stdout, re.M
    )


def _check_card(place: Place, runtime: Any, handlers: set[str] | None):
    setting = f"models.{place.role}.device"
    if not runtime:
        if not place.cards:
            raise ValueError(
                f"{setting} is empty, and nothing here chooses a card"
            )
        raise ValueError(
            f"Kubernetes has no RuntimeClass {place.runtime}, which "
            f"{setting} needs"
        )
    handler = runtime.get("handler", place.runtime)
    if handlers is not None and handler not in handlers:
        raise ValueError(f"The node has no runtime handler {handler}.")
    if not place.cards:
        return
    listed = _listed_cards()
    if place.cards == "all" and place.role == "reranker" and len(listed) > 1:
        raise ValueError(
            "models.reranker.device must name one card, or two different "
            "cards, both by number or both by UUID."
        )
    names = {name for card in listed for name in card}
    if not listed or (
        place.cards != "all" and not names.issuperset(place.cards.split(","))
    ):
        raise ValueError(f"nvidia-smi doesn't list the card in {setting}")


def check_cards(
    rows: Sequence[Mapping[str, Any]],
    get: Callable[[str, str], Any],
    status: Mapping[str, Any],
):
    """Stop before the long steps if a model can't get its card later."""
    handlers = None
    if status.get("runtimeHandlers") is not None:
        handlers = {item["name"] for item in status["runtimeHandlers"]}
    needed = 0
    for place in places(rows):
        if place.runtime:
            _check_card(place, get("runtimeclass", place.runtime), handlers)
            needed += place.count
    # The operator installs the device plug-in before running install.
    available = int(status.get("allocatable", {}).get("nvidia.com/gpu", 0))
    if needed > available:
        unit = "card" if needed == 1 else "cards"
        raise ValueError(
            f"Kubernetes must choose {needed} {unit} but has {available}."
        )


def prepare(folder: Path, roles: Sequence[str]):
    """Fill the read-only mount of Ollama, and keep each complete file."""
    store = folder / "models/api"
    blobs = store / "blobs"
    for place in (store, blobs):
        place.mkdir(mode=0o700, exist_ok=True)
    trained = {
        "scope": (
            "for the subject check, 5.2 GB",
            SCOPE_WEIGHTS_URL,
            SCOPE_WEIGHTS_DIGEST,
        ),
        "question": (
            "for the questions, 6.2 GB",
            QUESTION_WEIGHTS_URL,
            QUESTION_WEIGHTS_DIGEST,
        ),
    }
    for role in roles:
        name, weights = OURS[role], None
        print(f"{name} SHA-256 {preparation.pinned_digest(name)}", flush=True)
        if role in trained:
            purpose, url, digest = trained[role]
            weights = blobs / f"sha256-{digest}"
            if not weights.exists():
                print(f"Downloading the model {purpose}.", flush=True)
                download(url, digest, weights)
        preparation.fetch(store, source=weights, names=[name])


def all_roles(role: str, roles: Mapping[str, Mapping[str, Any]]):
    """Return this role and those that the answer model also has."""
    if role != "answer":
        return [role]
    optional = ["question"] + ["summary"] * has_summary(roles)
    return [role, *(name for name in optional if not roles.get(name))]


def is_tested(role: str, model: Mapping[str, Any]):
    """Whether install asks this model before it changes the site."""
    ours_elsewhere = role == "question" and bool(model.get("address"))
    return model.get("api") == "openai" or ours_elsewhere


def services(roles: Mapping[str, Mapping[str, Any]], keys: Mapping[str, str]):
    """Yield each role that a service has."""
    for role in CHAT_ROLES:
        model = roles.get(role, {})
        if not is_tested(role, model):
            continue
        service = ModelService(
            model["address"].rstrip("/"),
            model.get("model", ""),
            model.get("effort", ""),
            keys.get(model.get("keySecret", ""), ""),
            model.get("temperature", ""),
        )
        yield role, service


def check(
    roles: Mapping[str, Mapping[str, Any]],
    keys: Mapping[str, str],
    pod: ModelCheck,
    changed: Container[str] = CHAT_ROLES,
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
            if "refused the key" in fault:
                fault += (
                    f". Check the key in models.{role}.keySecret, and whether "
                    "it may use this model."
                )
            raise ValueError(f"the test of models.{role} failed: {fault}")
