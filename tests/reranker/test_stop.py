"""Stop the running program as Kubernetes does."""

import json
import multiprocessing
import threading
from http.client import HTTPConnection
from multiprocessing.connection import Connection
from unittest.mock import patch

from depositarai.reranker import model, server
from depositarai.reranker.server import Server

from .fixtures import cpu_ranker


def serve(pipe: Connection):
    """Run the program without a card, on any free port."""
    waits_again = threading.Event()

    def score(_query, passages, _deadline):
        # A signal would cut the request off while the program accepts it.
        waits_again.clear()
        waits_again.wait()
        pipe.send("ranking")
        pipe.recv()
        return [1] * len(passages)

    def load(ranker, _directory):
        vars(ranker).update(vars(cpu_ranker()), _score_batch=score)

    def listen(_address, ranker):
        listener = Server(("127.0.0.1", 0), ranker)
        listener.service_actions = waits_again.set
        pipe.send(listener.server_port)
        return listener

    with (
        patch.object(model.Ranker, "__init__", load),
        patch.object(server, "Server", listen),
    ):
        server.main()


def test_a_stop_waits_only_for_the_running_ranking():
    context = multiprocessing.get_context("spawn")
    pipe, theirs = context.Pipe()
    process = context.Process(target=serve, args=(theirs,), daemon=True)
    process.start()
    theirs.close()
    connection = HTTPConnection("127.0.0.1", pipe.recv(), timeout=10)
    raw = json.dumps({"query": "rain", "passages": ["one"]})
    connection.request(
        "POST", "/rerank", raw, {"Content-Type": "application/json"}
    )
    assert pipe.recv() == "ranking"
    process.terminate()
    pipe.send("go on")
    assert connection.getresponse().status == 200
    process.join(10)
    assert process.exitcode == 0
