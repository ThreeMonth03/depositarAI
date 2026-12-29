"""Look for missing entries of descriptions with a language model at night.

The page that checks a dataset shows what the model finds. The site's answer
model leaves the cards for it. So this starts no new record after two hours,
ends at the first failure, and the next night goes on.
"""

import argparse
import json
import os
import random
import signal
import sys
import time
from collections.abc import Callable, Mapping
from functools import partial
from http.client import HTTPException
from pathlib import Path
from subprocess import SubprocessError
from typing import Any, cast

from depositarai import private_io
from depositarai.api.shared.model_service import ModelService
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.conditions.fact_question import MAX_TOKENS, MODEL, MODEL_SHA
from depositarai.model_policy import ANSWER_MODEL, OLLAMA_BASE_URL
from depositarai.ollama import OPTIONS, AnswerModelClient, resident_model
from depositarai.serialization import canonical_json, strict_json
from depositarai.transport.http import HTTPRequest

from .catalog_report import checked_catalog
from .cluster import Cluster
from .file_problems import READ_ERRORS, active_catalog, failed, settings
from .record import name

MAX_SECONDS = 120 * 60
# In the gap between two questions, a visitor who waits gets the cards. Then
# this program leaves them alone for the pause.
GAP_SECONDS = 1
PAUSE_SECONDS = 5 * 60
LOAD_SECONDS = 120


def is_loaded(client: AnswerModelClient, digest: str):
    """Say whether this model is on the cards now."""
    ollama = cast("ModelTransport", client.transport)
    # It refuses this address, so this goes to Ollama directly.
    request = HTTPRequest("GET", ollama.origin + "/api/ps", ())
    loaded = ollama.transport.send(request, timeout=5, max_bytes=65536)
    return bool(resident_model(strict_json(loaded.body), client.model, digest))


def ask(
    client: AnswerModelClient,
    prompt: str,
    schema: Mapping[str, Any],
    texts: Mapping[str, Any],
    *,
    max_tokens: int,
):
    """Ask once without reasoning. An incomplete reply counts as empty."""
    time.sleep(GAP_SECONDS)
    if not is_loaded(client, MODEL_SHA):
        time.sleep(PAUSE_SECONDS)
        # Loaded by the question itself, Gemma would keep a visitor waiting
        # for longer than CHECK_TIMEOUT_S in scope.py.
        _load(client, MODEL)
    query = json.dumps(texts, ensure_ascii=False)
    reply = client.generate(
        prompt, query, schema, think=False, max_tokens=max_tokens
    )
    done = reply["status"] == "ok"
    return json.loads(reply["visible_output"]) if done else {}


def _load(client: AnswerModelClient, model: str):
    # With other options, the next question would load the model once more.
    body = {"messages": [], "stream": False, "options": OPTIONS}
    raw = json.dumps({**body, "model": model}).encode()
    request = HTTPRequest("POST", OLLAMA_BASE_URL + "/api/chat", (), raw)
    reply = client.transport.send(
        request, timeout=LOAD_SECONDS, max_bytes=65536
    )
    if reply.status != 200 or strict_json(reply.body).get("done") is not True:
        raise ValueError(f"Ollama can't load {model}")


def site_api(config: Mapping[str, Any]):
    """Return the cluster, and the container of the API in use."""
    with active_catalog(config) as (_, active, _):
        slot = active["slot"]
    cluster = Cluster(config, time.monotonic() + 60)
    spec = cluster.get("deployment", name(slot))["spec"]["template"]["spec"]
    return cluster, spec["containers"][0]


def connect(cluster: Cluster, api: Mapping[str, Any], *model: str):
    """Return the client for this name and digest, or why there is none."""
    # The chart sets one of these if no model for answers is on a card here.
    names = ("ANSWER_ADDRESS", "ANSWER_CPU", "LITERAL_SEARCH")
    given = {row["name"] for row in api["env"]}
    if any(f"SEARCH_API_{key}" in given for key in names):
        return "no answer model runs on a card of this machine"
    service = ModelService(f"http://{cluster.peer('answer-model')}:11434")
    ollama = ModelTransport("answer", keep_alive=-1, service=service)
    try:
        return AnswerModelClient(ollama, *model)
    except ValueError:
        return f"the site's Ollama needs {model[0]}. See the handbook"


def _night(config: Mapping[str, Any]):
    # Readers of the catalog need the names that the settings have just set.
    from depositarai.conditions import found_facts

    file, limit = found_facts.ANSWERS_FILE, found_facts.MAX_ANSWERS_BYTES
    end = time.monotonic() + MAX_SECONDS
    cluster, api = site_api(config)
    if all(mount["name"] != "found-facts" for mount in api["volumeMounts"]):
        return "Nothing to do: inputs.foundFacts is empty."
    client = connect(cluster, api, MODEL, MODEL_SHA)
    if isinstance(client, str):
        return f"Nothing to do: {client}."
    asker = partial(ask, client, max_tokens=MAX_TOKENS)
    bundle, checks = checked_catalog(config)
    asked = (found_facts.question(bundle, *row) for row in checks.items())
    questions = {q.digest(): q for q in asked if q}
    folder = Path(config["root"], "cache", found_facts.FOLDER)
    with private_io.locked_directory(folder) as fd:
        saved = found_facts.read_answers(folder)
        try:
            private_io.read_file(fd, file, mode=0o600, max_bytes=limit)
        except FileNotFoundError:
            pass
        except ValueError:
            os.unlink(file, dir_fd=fd)  # Nobody could replace such a file.
        # Forget the answers about records that have changed or are gone.
        answers = {key: saved[key] for key in questions if key in saved}
        save = partial(
            private_io.write_file, fd, file, replace=True, max_bytes=limit
        )
        save(canonical_json(answers))
        left = [key for key in questions if key not in answers]
        # A record that always fails must not keep the others from their turn.
        random.shuffle(left)
        try:
            if left:
                _load(client, MODEL)
            while left and time.monotonic() < end:
                key = left.pop()
                answers[key] = questions[key].answer(asker)
                save(canonical_json(answers))
        finally:
            _load(client, ANSWER_MODEL)
    return f"{len(answers)} of {len(questions)} datasets have an answer."


def main(set_site: Callable[[object], None]):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("config", type=Path, help="refresh-settings.json")
    args = parser.parse_args()
    # After `systemctl stop`, too, the answer model must come back.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    try:
        print(_night(settings(args.config, set_site)))
    except (*READ_ERRORS, HTTPException, SubprocessError) as error:
        return failed(error, f"{error!r}. Check the site and its model.")
    return 0
