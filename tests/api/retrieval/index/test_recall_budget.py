"""Check the shared deadline and failures in supplemental recall."""

from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from depositarai.api.retrieval import index
from depositarai.api.shared import backend, backend_contract
from depositarai.api.shared.stages import capture_stages
from tests.api.retrieval.fixtures.index import RecallCase
from tests.support.recall_fixture import retrieve


class WithdrawnRecallTests(RecallCase):
    def test_supplemental_failure_keeps_all_twenty_primary_area_hits(self):
        client = self.area_client(unknown=0, inside=20)
        started = Event()

        def search(body):
            filters = body["query"]["bool"]["filter"][0]["bool"]["filter"]
            if client.area_filter in filters:
                started.set()
                raise failure
            self.assertTrue(started.wait(2))
            return self.search_response(body)

        for failure in (TimeoutError("supplemental recall"), OSError("index")):
            started.clear()
            with (
                self.subTest(error=type(failure).__name__),
                capture_stages(True) as trace,
                patch.object(client, "_search", side_effect=search) as mock,
            ):
                hits = client.retrieve(
                    "降雨", {"place": "region:北部"}, "lexical", None
                )
                self.assertEqual(self.ids[:20], [key for key, _ in hits])
                self.assertEqual(2, mock.call_count)
                self.assertEqual(
                    1, trace.turn_data()["supplemental_recall_failures"]
                )

    def test_four_slow_query_forms_fit_the_retrieval_deadline(self):
        # Each primary request must overlap its in-area request. A serial
        # pair cannot reach the rendezvous, even on a fast machine.
        pair = Barrier(2, timeout=3)
        queries = ["rain", "rainfall", "降雨", "雨量"]
        vectors = [[0.1] * 768] * len(queries)
        for client, conditions, expected_calls in (
            (self.client(()), {}, 8),
            (
                self.area_client(unknown=20, inside=1),
                {"place": "region:北部"},
                16,
            ),
        ):
            deadline = backend_contract.CallDeadline(
                backend.RETRIEVAL_TIMEOUT_S
            )

            def search(body):
                self.assertIs(
                    backend_contract.current_deadline.get(), deadline
                )
                if conditions:
                    pair.wait()
                return self.search_response(body)

            with patch.object(client, "_search", side_effect=search) as mock:
                fused, branches = deadline.run(
                    retrieve, client, queries, conditions, vectors, 40
                )
            self.assertEqual(expected_calls, mock.call_count)
            self.assertEqual({"lexical", "vector"}, branches.keys())
            if conditions:
                self.assertIn(self.ids[20], [hit.id for hit in fused])

    def test_optional_recall_cannot_consume_primary_deadline(self):
        client = self.area_client(unknown=1, inside=1)
        pending = Mock()
        pending.result.side_effect = TimeoutError
        clock = SimpleNamespace(monotonic=lambda: 100)
        with (
            patch.object(backend_contract, "time", clock),
            patch.object(
                index._area_recall_workers, "submit", return_value=pending
            ),
            patch.object(client, "_recall", return_value=[(self.ids[0], 2.0)]),
        ):
            fused, branches = backend_contract.CallDeadline(0.25).run(
                retrieve,
                client,
                ["rain"],
                {"place": "region:北部"},
                [[0.1] * 768],
                2,
            )
        self.assertEqual(
            [0.125, 0.125],
            [wait.kwargs["timeout"] for wait in pending.result.call_args_list],
        )
        self.assertIn(self.ids[0], [hit.id for hit in fused])
        self.assertEqual([self.ids[0]], branches["vector"])
