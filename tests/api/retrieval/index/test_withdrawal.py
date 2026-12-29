"""Check the excluded IDs in the request, recall and returned hits."""

import json
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from depositarai import eligibility
from depositarai.api.retrieval import index
from depositarai.api.shared import backend
from depositarai.catalog import embedding
from depositarai.catalog.metadata import normalize_package
from depositarai.conditions import index_fields
from depositarai.transport.http import HTTPResponse
from tests.api.retrieval.fixtures.index import INDEX, IndexCase, RecallCase
from tests.support.ckan import dataset
from tests.support.dataset_fixtures import IDS, formats


class WithdrawnRecallTests(RecallCase):
    def test_withdrawn_top_documents_leave_every_slot_to_eligible_ones(self):
        # The twenty best-ranked documents fill a whole request.
        for count, branch in product((5, 20, 35), ("lexical", "vector")):
            client = self.client(self.ids[:count])
            with self.subTest(count=count, branch=branch):
                self.assertEqual(
                    self.ids[count:][:20], self.recall(client, branch)
                )

    def test_a_small_exclusion_does_not_enumerate_the_catalog(self):
        client = self.client([self.ids[0], "absent"])

        class Documents(dict):
            def keys(self):
                raise AssertionError("full catalog scan")

        client.by_id = Documents(client.by_id)
        self.assertEqual(
            client.dataset_filter,
            {"bool": {"must_not": [{"ids": {"values": self.ids[:1]}}]}},
        )

    def test_the_index_gets_the_shorter_list_of_datasets(self):
        for count, sent in ((0, None), (5, 5), (35, 5), (40, 0)):
            client = self.client(self.ids[:count])
            text = json.dumps(client.dataset_filter)
            with self.subTest(count=count):
                self.assertEqual(sent or 0, text.count("00000000-0000"))
                self.assertEqual(count == 5, "must_not" in text)
                if count == 35:
                    self.assertEqual(
                        {"ids": {"values": self.ids[35:]}},
                        client.dataset_filter,
                    )

    def test_valid_vector_request_fits_with_area_and_withdrawals(self):
        urls = []
        for number in range(3530):
            package = dataset(
                number, name=f"{number:04d}" + "a" * 252, title="Fixture"
            )
            _, url, _ = normalize_package(package, {})
            urls.append(url)
        identifiers = [
            f"00000000-0000-4000-8000-{number:012d}"
            for number in range(len(urls))
        ]
        self.bundle.documents = [
            {"dataset_id": identifier, "url": url}
            for identifier, url in zip(identifiers, urls, strict=True)
        ]
        self.bundle.by_id = {
            row["dataset_id"]: row for row in self.bundle.documents
        }
        # A longer list is never sent: the search then names the rest.
        excluded = identifiers[: len(identifiers) // 2]
        client = self.client(excluded)
        origin = "https://index.example.test/_search"
        transport = Mock()
        transport.send.return_value = HTTPResponse(
            200, (), json.dumps(self.response([])).encode(), origin
        )

        def search(body):
            return embedding.json_request(transport, origin, body, timeout=1)

        key = "radius:121.5000000,25.0500000,50.000000"
        vector = [0.00123456789] * 768
        with patch.object(client, "_search", side_effect=search) as request:
            self.assertEqual([], client.retrieve("rain", {}, "vector", vector))
            client.area_filter = index.area_filter(key)
            self.assertEqual(
                [],
                client.retrieve("rain", {"place": key}, "vector", vector),
            )
        outer = request.call_args.args[0]["query"]["bool"]
        expected = {"bool": {"must_not": [{"ids": {"values": excluded}}]}}
        knn = outer["must"][0]["nested"]["query"]["knn"]
        inner = knn[index_fields.VECTOR_FIELD]["filter"]["bool"]
        self.assertEqual(expected, inner["filter"][-1])

    def test_ids_outside_the_bundle_change_nothing(self):
        stranger = "00000000-0000-4000-8000-999999999999"
        for withdrawn in ((), (stranger,)):
            with self.subTest(withdrawn=withdrawn):
                self.assertEqual(
                    self.ids[:20],
                    self.recall(self.client(withdrawn), "lexical"),
                )

    def test_a_withdrawn_hit_fails_instead_of_being_dropped(self):
        response = self.response([source for _, source in self.indexed[:3]])
        with self.assertRaises(ValueError):
            index.validate_hits(
                response, self.bundle, INDEX, {}, frozenset(self.ids[1:2])
            )
        self.assertEqual(
            self.ids[:3],
            [
                identifier
                for identifier, _ in index.validate_hits(
                    response, self.bundle, INDEX, {}, frozenset()
                )
            ],
        )

    def test_a_full_withdrawal_list_fits_one_worker_request(self):
        withdrawn = [
            f"00000000-0000-4000-8000-{n:012d}"
            for n in range(eligibility.MAX_DATASETS)
        ]
        encoded = backend._bounded(
            {
                "query": "氣候",
                "top_k": 20,
                "conditions": {},
                "withdrawn": withdrawn,
            },
            backend.MAX_WORKER_BYTES,
        )
        self.assertLess(len(encoded), backend.MAX_WORKER_BYTES)
        self.assertEqual(
            eligibility.MAX_DATASETS, len(index.withdrawn_ids(withdrawn))
        )

    def test_search_passes_valid_withdrawn_ids_to_the_index_client(self):
        payload = {
            "query": "氣候",
            "top_k": 5,
            "conditions": {},
            "withdrawn": [self.ids[1], self.ids[0]],
        }
        settings = SimpleNamespace(
            bundle_path=Path("/catalog"), manifest_sha256="b" * 64
        )
        with (
            patch.object(index, "sealed_bundle", return_value=self.bundle),
            patch.object(
                index, "IndexClient", side_effect=RuntimeError
            ) as client,
        ):
            with self.assertRaises(RuntimeError):
                index.retrieve_from_index(payload, settings)
            client.assert_called_once_with(
                self.bundle, frozenset(self.ids[:2])
            )
            client.reset_mock()
            for withdrawn in (
                None,
                (self.ids[0],),
                [self.ids[0]] * 2,
                [self.ids[0][:-1] + "A"],
                [1],
                ["00000000-0000-4000-8000-%012d" % n for n in range(10001)],
            ):
                with (
                    self.subTest(withdrawn=str(withdrawn)[:60]),
                    self.assertRaises(ValueError),
                ):
                    index.retrieve_from_index(
                        {**payload, "withdrawn": withdrawn}, settings
                    )
            with self.assertRaises(ValueError):
                index.retrieve_from_index(
                    {k: v for k, v in payload.items() if k != "withdrawn"},
                    settings,
                )
            client.assert_not_called()


class IndexBoundaryTests(IndexCase):
    def test_a_choice_and_a_withdrawal_both_remove_candidates(self):
        self.bundle.ids_by_choice = {"language": {("eng",): [IDS[0]]}}
        payload = {
            "query": "water",
            "top_k": index.MAX_RETRIEVED,
            "conditions": {"language": formats(["zho"])},
            "withdrawn": [IDS[1]],
        }
        with (
            patch.object(index, "sealed_bundle", return_value=self.bundle),
            patch.object(
                index, "IndexClient", side_effect=RuntimeError
            ) as client,
            self.assertRaises(RuntimeError),
        ):
            index.retrieve_from_index(payload, None)
        client.assert_called_once_with(self.bundle, {IDS[0], IDS[1]})
