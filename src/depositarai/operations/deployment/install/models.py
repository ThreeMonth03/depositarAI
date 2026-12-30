"""Check and prepare the models here, and test each service elsewhere."""

import re
import subprocess
from collections.abc import Callable, Container, Iterator, Mapping, Sequence
from dataclasses import dataclass
from hashlib import file_digest
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from depositarai.api.shared.model_service import ModelService
from depositarai.catalog import embedding
from depositarai.model_policy import (
    ANSWER_MODEL,
    ANSWER_MODEL_DIGEST,
    SCOPE_MODEL,
)
from depositarai.operations.deployment.release.commands import (
    _deployments,
    _template,
)
from depositarai.operations.models import model_source, preparation
from depositarai.operations.shared.source_identity import run_captured_command
from depositarai.serialization import strict_json

from .inputs import MODEL_FOLDER, ROOT
from .network import ModelCheck

ROLES = ("answer", "scope", "summary")


def has_summary(roles: Mapping[str, Mapping[str, Any]]):
    return roles.get("reranker", {}).get("enabled", True)


# What the chart calls the program of each model that it starts.
PROGRAMS = {
    "answer-model": "answer",
    "scope-model": "scope",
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


def answer_on_card(models: Mapping[str, Mapping[str, Any]]):
    """The chart starts the pinned answer on a card of this machine."""
    answer = models.get("answer")
    return bool(
        answer and not answer.get("address") and answer.get("device") != "cpu"
    )


def _local_scope(models: Mapping[str, Mapping[str, Any]]) -> bool:
    scope = models.get("scope") or {}
    return bool(models.get("answer")) and not (
        scope.get("address") or scope.get("use")
    )


def local_answer(models: Mapping[str, Mapping[str, Any]]) -> bool:
    """Tell whether the chart starts the answer model with a public file.

    Our own model for the subject check isn't public. Whoever has it puts both
    files into the folder.
    """
    answer = models.get("answer")
    return bool(
        answer and not answer.get("address") and not _local_scope(models)
    )


def _has_size(path: Path, size: int) -> bool:
    try:
        return path.is_file() and path.stat().st_size == size
    except FileNotFoundError:
        return False


def _answer_files(folder: Path) -> Iterator[tuple[Path, int]]:
    """List each file of the public answer download with its size."""
    store = folder / "models/api"
    raw = preparation.verified_bytes(
        preparation.pinned_manifest(ANSWER_MODEL), ANSWER_MODEL_DIGEST
    )
    yield store / preparation.manifest_path(ANSWER_MODEL), len(raw)
    for name, record in preparation._blob_records(raw):
        yield store / name, record["bytes"]


def missing_answer_bytes(folder: Path) -> int:
    """Allow for every file the public answer download still has to write."""
    return sum(
        size
        for path, size in _answer_files(folder)
        if not _has_size(path, size)
    )


def _wrong_files(
    store: Path, model: str, expected: str, *, read: bool = False
) -> list[str]:
    """Name each file of a model that is missing or has the wrong size.

    :param read: read the weights too, to find a damaged file
    """
    manifest = preparation.manifest_path(model)
    if not _matches(store / manifest, expected):
        return [manifest]
    raw = (store / manifest).read_bytes()
    return [
        name
        for name, record in preparation._blob_records(raw)
        if not (
            _matches(store / name, record["sha256"])
            if read
            else _has_size(store / name, record["bytes"])
        )
    ]


def _check_embedding(folder: Path, digest: str):
    """Refuse a model folder that doesn't have the model of the settings."""
    store = folder / MODEL_FOLDER
    if digest == embedding.MODEL_DIGEST and not store.exists():
        # The installation downloads this one.
        return
    wrong = _wrong_files(store, embedding.MODEL, digest, read=True)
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


def check_stores(
    folder: Path, models: Mapping[str, Mapping[str, Any]], digest: str
):
    """Check the stores that install can't fill by itself, and their folder.

    :param digest: the SHA-256 of the manifest of the embedding model.
    """
    downloads = local_answer(models) or not (folder / MODEL_FOLDER).exists()
    if downloads and (folder / "models").is_dir():
        # The downloads refuse a folder that others can change, but only later.
        with model_source.open_source_root(folder / "models"):
            pass
    _check_embedding(folder, digest)
    if local_answer(models):
        _refuse_wrong_sizes(folder)
    if not _local_scope(models):
        return
    store = folder / "models/api"
    wrong = _wrong_files(store, SCOPE_MODEL, preparation.PINS[SCOPE_MODEL])
    if wrong == [preparation.manifest_path(SCOPE_MODEL)]:
        raise ValueError(
            "Under models, write scope: {use: answer}. Our own model for the "
            "subject check isn't published."
        )
    if not models["answer"].get("address"):
        wrong += _wrong_files(store, ANSWER_MODEL, ANSWER_MODEL_DIGEST)
    if wrong:
        raise ValueError(
            f"Missing in {store}, or of the wrong size: {', '.join(wrong)}"
        )


def _refuse_wrong_sizes(folder: Path):
    """The download keeps a file under its name, and then finds it wrong."""
    for path, size in _answer_files(folder):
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
