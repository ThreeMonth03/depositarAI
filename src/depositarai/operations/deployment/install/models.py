"""Ask each model service of the settings one question before the rest.

The question is invented. A good reply shows that the service takes the key,
knows the model and keeps to a JSON schema.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from depositarai.api.shared.model_service import ModelService
from depositarai.api.shared.setup_errors import SetupError
from depositarai.model_policy import PLANNER_MODEL, PLANNER_MODEL_DIGEST
from depositarai.operations.models import preparation
from depositarai.serialization import strict_json
from depositarai.transport.http import UrllibTransport

# Some services load the model only when somebody asks it.
SECONDS = 120
REPLIES = [{"colour": "green"}, {"colour": "red"}]
QUESTION = {
    "model": "",
    "messages": [{"role": "user", "content": "Which colour has grass?"}],
    "format": {
        "type": "object",
        "properties": {"colour": {"type": "string", "enum": ["green", "red"]}},
        "required": ["colour"],
    },
}


def local_answer(models: Mapping[str, Mapping[str, Any]]):
    """The chart starts the pinned answer on GPUs without a private scope."""
    answer = models["answer"]
    return (
        not answer["address"]
        and answer["device"] != "cpu"
        and models["scope"]["use"] == "answer"
    )


def prepare_answer(folder: Path):
    """Resume the verified download into the read-only mount of Ollama."""
    store = folder / "models/api"
    store.mkdir(mode=0o700, exist_ok=True)
    print(f"{PLANNER_MODEL} SHA-256 {PLANNER_MODEL_DIGEST}", flush=True)
    preparation.fetch(store, answer_only=True)


def check(models: Mapping[str, Mapping[str, Any]], keys: Mapping[str, str]):
    """Stop if the service of a role can't do what the search needs.

    :param models: the part `models` of the settings
    :param keys: the key in each Secret that the settings name
    """
    if not models.get("reranker", {}).get("enabled", True):
        print("The site will show no AI summary: the reranker is off.")
    asked = set()
    for role, model in models.items():
        if model.get("api") != "openai":
            continue
        service = ModelService(
            model["address"].rstrip("/"),
            model["model"],
            model.get("effort", ""),
            keys.get(model.get("keySecret", ""), ""),
        )
        # Only Kubernetes knows the names in the cluster.
        host = urlsplit(service.address).hostname or ""
        inside = host.endswith((".svc", ".svc.cluster.local"))
        if inside or service in asked:
            continue
        asked.add(service)
        if role == "answer":
            print(f"Each question of a visitor will go to {host}.")
        print(f"Asking the model of {role} a question.", flush=True)
        if fault := _fault(service):
            if name := model.get("keySecret"):
                fault += f" (Secret {name})"
            raise ValueError(f"the test of models.{role} failed: {fault}")


def _fault(service: ModelService):
    """Return what is wrong with the reply, or nothing."""
    try:
        response = UrllibTransport().send(
            service.request(QUESTION), timeout=SECONDS, max_bytes=1024**2
        )
        reply = strict_json(service.reply(QUESTION, response))
        if reply["done_reason"] != "stop":
            return "the model's reply is incomplete"
        if strict_json(reply["message"]["content"].encode()) in REPLIES:
            return ""
    except SetupError as error:
        return str(error)
    except TimeoutError:
        return f"the service didn't answer in {SECONDS} seconds"
    except OSError:
        return "this machine can't reach the service"
    except ValueError:
        pass
    return "the reply doesn't follow the JSON schema"
