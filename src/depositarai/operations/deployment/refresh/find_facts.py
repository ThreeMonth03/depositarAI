"""Look for missing entries of descriptions with a language model at night.

The page that checks a dataset shows what the model finds. The site's answer
model leaves the cards for it. So this starts no new record after two hours,
ends if Ollama fails, and the next night goes on. However it ends, systemd
then starts it with `--restore`, which brings the answer model back.
"""

import argparse
import json
import os
import random
import signal
import sys
import time
from collections.abc import Callable, Mapping
from contextlib import ExitStack, suppress
from functools import partial
from http.client import HTTPException
from pathlib import Path
from subprocess import SubprocessError
from typing import Any, cast

from depositarai import private_io
from depositarai.api.shared.answer_model import ReplyError
from depositarai.api.shared.json_schema import matches_schema
from depositarai.api.shared.model_service import ModelService
from depositarai.api.shared.model_transport import ModelTransport
from depositarai.conditions.fact_question import MAX_TOKENS, MODEL, MODEL_SHA
from depositarai.model_policy import (
    ANSWER_MODEL,
    ANSWER_MODEL_DIGEST,
    OLLAMA_BASE_URL,
)
from depositarai.ollama import OPTIONS, AnswerModelClient, resident_model
from depositarai.serialization import canonical_json, strict_json
from depositarai.transport.http import HTTPRequest

from .catalog_report import checked_catalog
from .cluster import Cluster
from .file_problems import READ_ERRORS, active_catalog, failed, settings
from .record import api_name

MAX_SECONDS = 120 * 60
# In the gap between two questions, a visitor who waits gets the cards. Then
# this program leaves them alone for the pause.
GAP_SECONDS = 1
PAUSE_SECONDS = 5 * 60
LOAD_SECONDS = 120
# The way back is tried again for so long, because the Pod may be starting.
RESTORE_SECONDS = 90
# This stands for a cut or damaged reply. No reader knows such an entry, so it
# counts as no answer.
NO_REPLY = {"": ""}
ERRORS = (*READ_ERRORS, HTTPException, SubprocessError)


def is_loaded(client: AnswerModelClient, digest: str):
    """Say whether this model is on the cards now."""
    ollama = cast("ModelTransport", client.transport)
    # It refuses this address, so this goes to Ollama directly.
    request = HTTPRequest("GET", ollama.origin + "/api/ps", ())
    loaded = ollama.transport.send(request, timeout=5, max_bytes=65536)
    if loaded.status != 200:
        raise ValueError("Ollama can't say what is loaded")
    return bool(resident_model(strict_json(loaded.body), client.model, digest))


def ask(
    client: AnswerModelClient,
    prompt: str,
    schema: Mapping[str, Any],
    texts: Mapping[str, Any],
):
    """Ask once without reasoning. A cut or damaged reply is an error."""
    time.sleep(GAP_SECONDS)
    if not is_loaded(client, MODEL_SHA):
        time.sleep(PAUSE_SECONDS)
        # Loaded by the question itself, Gemma would keep a visitor waiting
        # for longer than CHECK_TIMEOUT_S in scope.py.
        _load(client, MODEL)
    query = json.dumps(texts, ensure_ascii=False)
    reply = client.generate(
        prompt, query, schema, think=False, max_tokens=MAX_TOKENS
    )
    if reply["status"] == "ok":
        with suppress(ValueError):
            answer = strict_json(reply["visible_output"].encode())
            if matches_schema(answer, schema):
                return answer
    raise ReplyError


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
    row = cluster.get("deployment", api_name(slot))
    spec = row["spec"]["template"]["spec"]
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


def _saved_answers(folder: Path, fd: int):
    """Read the saved answers, and delete the files that are in the way."""
    from depositarai.conditions import found_facts

    for rest in folder.glob(".record-*"):
        rest.unlink()  # A kill during a save leaves such a file.
    saved = found_facts.read_answers(folder)
    file, limit = found_facts.ANSWERS_FILE, found_facts.MAX_ANSWERS_BYTES
    try:
        private_io.read_file(fd, file, mode=0o600, max_bytes=limit)
    except FileNotFoundError:
        pass
    except ValueError:
        os.unlink(file, dir_fd=fd)  # Nobody could replace such a file.
    return saved


def _night(config: Mapping[str, Any]):
    # Readers of the catalog need the names that the settings have just set.
    from depositarai.conditions import found_facts

    file, limit = found_facts.ANSWERS_FILE, found_facts.MAX_ANSWERS_BYTES
    end = time.monotonic() + MAX_SECONDS
    cluster, api = site_api(config)
    if all(mount["name"] != "found-facts" for mount in api["volumeMounts"]):
        return "Nothing to do: inputs.foundFacts is empty."
    # The answer model must be there, too, because it has to come back.
    for model in ((ANSWER_MODEL, ANSWER_MODEL_DIGEST), (MODEL, MODEL_SHA)):
        client = connect(cluster, api, *model)
        if isinstance(client, str):
            return f"Nothing to do: {client}."
    asker = partial(ask, client)
    folder = Path(config["root"], "cache", found_facts.FOLDER)
    # A release holds the lock of the refresh, and `install` looks at this
    # one, too. So take it first, and then read the catalog.
    with private_io.locked_directory(folder) as fd:
        bundle, checks = checked_catalog(config)
        asked = (found_facts.question(bundle, *row) for row in checks.items())
        # Datasets with the same texts share a question.
        datasets = [(q.digest(), q) for q in asked if q]
        questions = dict(datasets)
        saved = _saved_answers(folder, fd)
        # Forget the answers about records that have changed or are gone.
        answers = {key: saved[key] for key in questions if key in saved}
        save = partial(
            private_io.write_file, fd, file, replace=True, max_bytes=limit
        )
        save(canonical_json(answers))
        left = [key for key in questions if key not in answers]
        if left:
            # A bad reply alone isn't worth a change of the models.
            left += [key for key in answers if answers[key] == NO_REPLY]
            _load(client, MODEL)
        # A record that always fails must not keep the others from their turn.
        random.shuffle(left)
        while left and time.monotonic() < end:
            key = left.pop()
            try:
                answers[key] = questions[key].answer(asker)
            except ReplyError:
                answers[key] = NO_REPLY
            save(canonical_json(answers))
    done = sum(answers.get(key, NO_REPLY) != NO_REPLY for key, _ in datasets)
    return f"{done} of {len(datasets)} datasets have an answer."


def _restore(config: Mapping[str, Any]):
    from depositarai.conditions.found_facts import FOLDER

    with ExitStack() as held:
        try:
            folder = Path(config["root"], "cache", FOLDER)
            held.enter_context(private_io.locked_directory(folder))
        except BlockingIOError:
            return (
                "Another run of find-facts has the cards. "
                "After its end, start find-facts --restore."
            )
        except (OSError, ValueError):
            pass  # Nobody can work without the folder.
        return _load_answer_model(config)


def _load_answer_model(config: Mapping[str, Any]):
    end = time.monotonic() + RESTORE_SECONDS
    cluster = Cluster(config, end + 60)
    label = "app.kubernetes.io/component=answer-model"
    while True:
        try:
            # During a restart, there can be no Pod for a moment.
            rows = cluster.get("deployments", "-l", label)["items"]
            if not any(row["spec"]["replicas"] for row in rows):
                return "This site has no answer model of its own."
            client = connect(
                cluster, {"env": ()}, ANSWER_MODEL, ANSWER_MODEL_DIGEST
            )
            if isinstance(client, str):
                raise ValueError(client)
            _load(client, ANSWER_MODEL)
            if is_loaded(client, ANSWER_MODEL_DIGEST):
                return f"{ANSWER_MODEL} is loaded."
            raise ValueError(f"{ANSWER_MODEL} isn't loaded")
        except ERRORS:
            if time.monotonic() > end:
                raise
        time.sleep(10)


def main(set_site: Callable[[object], None]):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("config", type=Path, help="refresh-settings.json")
    parser.add_argument(
        "--restore",
        action="store_true",
        help="only load the answer model again, also during a stop",
    )
    args = parser.parse_args()
    work, on_stop = _night, lambda *_: sys.exit()
    advice = "Check the site and its model."
    if args.restore:
        work, on_stop = _restore, signal.SIG_IGN
        advice = "The next search loads the answer model."
    signal.signal(signal.SIGTERM, on_stop)
    try:
        print(work(settings(args.config, set_site)))
    except ERRORS as error:
        return failed(error, f"{error!r}. {advice}")
    return 0
