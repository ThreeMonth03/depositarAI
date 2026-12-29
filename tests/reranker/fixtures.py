"""Stand in for a GPU ranker and control the batch clock."""

import http.client
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from depositarai.reranker import model, server
from depositarai.reranker.server import Server


class CUDAOutOfMemoryError(RuntimeError):
    """Stand-in for the CUDA exception with no PyTorch import."""


def cpu_ranker():
    ranker = model.Ranker.__new__(model.Ranker)
    ranker._batch_times = {}
    ranker._request_rejected_since = None
    ranker.torch = SimpleNamespace(
        cuda=SimpleNamespace(OutOfMemoryError=CUDAOutOfMemoryError)
    )
    ranker.tokenizer = Mock(
        side_effect=lambda texts, **_: {"input_ids": [[t] for t in texts]}
    )
    ranker._score_batch = Mock(
        side_effect=lambda _query, docs, _deadline: [
            i + 1 for i in range(len(docs))
        ]
    )
    return ranker


def batch_text(encoded, indices):
    prompts = [encoded["input_ids"][i][0] for i in indices]
    query = prompts[0].split(" \n \n passage:")[0].removeprefix("question:")
    return query, [text.split("passage:")[1] for text in prompts]


def batch_clock(test, *extra_modules):
    clock = SimpleNamespace(now=100.0)
    # Keep asyncio and thread waits on the real clock.
    fake_time = SimpleNamespace(monotonic=lambda: clock.now)
    for module in (model, server, *extra_modules):
        test.enterContext(patch.object(module, "time", fake_time))
    return clock


class HTTPFixture(unittest.TestCase):
    def setUp(self):
        self.ranker = cpu_ranker()
        self.server = Server(("127.0.0.1", 0), self.ranker)
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, raw, path="/rerank", headers=None):
        connection = http.client.HTTPConnection(
            *self.server.server_address, timeout=3
        )
        try:
            connection.request(
                "POST",
                path,
                raw,
                headers or {"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()
