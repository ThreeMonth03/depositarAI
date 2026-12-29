"""Check the index connection and the embedding request budget."""

import json
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.retrieval import index
from depositarai.api.shared import backend_contract
from depositarai.catalog import embedding
from tests.api.retrieval.fixtures.index import BINDING, IndexCase


class IndexBoundaryTests(IndexCase):
    def test_index_transport_builds_the_pinned_opener_once(self):
        context = object()
        with (
            patch.object(index, "load_binding", return_value=BINDING),
            patch.object(index, "service_address"),
            patch.object(
                index.ssl, "create_default_context", return_value=context
            ) as create,
            patch("urllib.request.build_opener") as build,
        ):
            index.IndexClient(self.bundle, ())
        create.assert_called_once_with(cafile="/run/index/root-ca.pem")
        # One opener for the index and one for the embedding transport.
        self.assertEqual(build.call_count, 2)
        self.assertIs(build.call_args_list[0].args[-1]._context, context)

    def test_embedding_identity_cpu_and_no_truncation(self):
        client = index.IndexClient.__new__(index.IndexClient)
        client.embedding_transport = object()
        self.enterContext(
            patch.object(
                index,
                "service_address",
                return_value="http://depositarai.test",
            )
        )
        tags = {
            "models": [
                {"name": embedding.MODEL, "digest": embedding.MODEL_DIGEST}
            ]
        }
        vectors = [[1.0] * 768, [0.5] * 768]
        with patch.object(
            client,
            "json_request",
            side_effect=[
                tags,
                {"model": embedding.MODEL, "embeddings": vectors},
            ],
        ) as send:
            # Embed each distinct prompt once and keep all ranking forms.
            results = client.embed(["水質", "water quality", "  水質 "])
            self.assertEqual([vectors[0], vectors[1], vectors[0]], results)
            self.assertIsNot(results[0], results[2])
            payload = send.call_args.args[2]
            self.assertEqual(
                [
                    "task: search result | query: 水質",
                    "task: search result | query: water quality",
                ],
                payload["input"],
            )
            self.assertIs(payload["truncate"], False)
            self.assertEqual(-1, payload["keep_alive"])
            self.assertEqual(payload["options"]["num_gpu"], 0)
        with patch.object(
            client,
            "json_request",
            side_effect=[
                tags,
                {"model": embedding.MODEL, "embeddings": vectors[:1]},
            ],
        ):
            with self.assertRaises(ValueError):
                client.embed(["水質", "water quality"])
        with patch.object(
            client, "json_request", return_value={"models": []}
        ) as send:
            with self.assertRaises(ValueError):
                client.embed(["水質"])
            self.assertEqual(send.call_count, 1)

    def test_embedding_transport_uses_the_remaining_retrieval_deadline(self):
        client = index.IndexClient.__new__(index.IndexClient)
        self.enterContext(
            patch.object(
                index,
                "service_address",
                return_value="http://depositarai.test",
            )
        )
        clock = [0.0]
        bounds = []

        def send(request, *, timeout, max_bytes):
            bounds.append(timeout)
            self.assertEqual(2 * 1024**2, max_bytes)
            if request.url.endswith("/api/tags"):
                clock[0] += 2.5
                value = {
                    "models": [
                        {
                            "name": embedding.MODEL,
                            "digest": embedding.MODEL_DIGEST,
                        }
                    ]
                }
            else:
                value = {"model": embedding.MODEL, "embeddings": [[1.0] * 768]}
            return SimpleNamespace(
                status=200, url=request.url, body=json.dumps(value).encode()
            )

        client.embedding_transport = SimpleNamespace(send=send)
        with patch.object(
            backend_contract,
            "time",
            SimpleNamespace(monotonic=lambda: clock[0]),
        ):
            deadline = backend_contract.CallDeadline(3)
            self.assertEqual(
                [[1.0] * 768], deadline.run(client.embed, ["水質"])
            )
            self.assertEqual([3, 0.5], bounds)
            bounds.clear()
            with self.assertRaises(backend_contract.BackendTimeout):
                backend_contract.CallDeadline(2).run(client.embed, ["水質"])
            self.assertEqual([2], bounds)
