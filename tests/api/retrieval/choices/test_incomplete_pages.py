"""Check what happens when one or both index branches are incomplete."""

from unittest.mock import patch

from tests.api.retrieval.fixtures.choices import ChoiceCase, IndexServer


class ChoiceSearchTests(ChoiceCase):
    def test_incomplete_index_pages_cannot_become_empty_answers(self):
        self.publish({"one": {}})
        self.backend.english = {"topic_en": ["water"]}
        original = IndexServer._search

        def search(client, body):
            vector = "nested" in body["query"]["bool"]["must"][0]
            reply = original(client, body)
            if vector in broken:
                reply["hits"]["hits"] = []
                reply.update(fault)
            return reply

        with patch.object(IndexServer, "_search", search):
            for fault in (
                {"timed_out": True},
                {"_shards": {"total": 2, "successful": 1, "failed": 1}},
                {"error": {"type": "unavailable"}},
                {},
            ):
                for broken in ({False}, {True}, {True, False}):
                    with self.subTest(fault=fault, broken=broken):
                        reply = self.send()
                        if False in broken:
                            self.assertEqual(503, reply.status_code)
                            self.assertIsNone(reply.json()["search"])
                        else:
                            self.assertEqual(200, reply.status_code)
                            result = reply.json()["search"]
                            self.assertEqual(1, len(result["cards"]))
                            self.assertIn(
                                "vector_recall_unavailable",
                                result["warnings"],
                            )
