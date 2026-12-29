"""Check how fused results reserve places for known and unknown areas."""

from itertools import product
from unittest.mock import patch

from depositarai.api.retrieval import index
from depositarai.catalog import spatial
from tests.api.retrieval.fixtures.index import RecallCase
from tests.support.recall_fixture import retrieve


class WithdrawnRecallTests(RecallCase):
    def test_both_branches_recall_a_match_behind_twenty_unknown_hits(self):
        client = self.area_client(unknown=20, inside=1)
        for branch in ("lexical", "vector"):
            with self.subTest(branch=branch):
                self.assertEqual(self.ids[:21], self.recall(client, branch))

    def test_fusion_reserves_area_matches_at_small_limits(self):
        client = self.area_client(unknown=20, inside=10)
        for inside in (1, 10):
            with (
                patch.object(self, "indexed", self.indexed[: 20 + inside]),
                patch.object(
                    client, "_search", side_effect=self.search_response
                ),
            ):
                for limit, reserve in (
                    (1, 1),
                    (5, 2),
                    (10, 3),
                    (20, 5),
                    (40, 10),
                ):
                    fused, _ = retrieve(
                        client,
                        ["降雨"],
                        {"place": "region:北部"},
                        [[0.1] * 768],
                        limit,
                    )
                    kept = min(inside, reserve)
                    with self.subTest(inside=inside, limit=limit):
                        self.assertEqual(
                            self.ids[: min(limit - kept, 20)]
                            + self.ids[20 : 20 + kept],
                            [hit.id for hit in fused],
                        )

    def test_fusion_keeps_the_unknown_hit_ahead_of_twenty_in_area_hits(self):
        client = self.area_client(unknown=1, inside=20)
        with patch.object(client, "_search", side_effect=self.search_response):
            for limit in (5, 10, 20, 40):
                with self.subTest(limit=limit):
                    fused, branches = retrieve(
                        client,
                        ["降雨"],
                        {"place": "region:北部"},
                        [[0.1] * 768],
                        limit,
                    )
                    self.assertEqual(
                        self.ids[: min(limit, 21)], [hit.id for hit in fused]
                    )
                    self.assertEqual(self.ids[:21], branches["lexical"])
                    self.assertEqual(self.ids[:21], branches["vector"])

    def test_map_recall_keeps_unknown_and_inside_hits_separately(self):
        client = self.area_client(unknown=2, inside=20)
        client.map_area = True
        for branch in ("lexical", "vector"):
            with self.subTest(branch=branch):
                self.assertEqual(self.ids[:12], self.recall(client, branch))

    def test_a_two_card_map_keeps_one_unknown_when_branches_disagree(self):
        client = self.area_client(unknown=2, inside=2)
        client.map_area = True

        def search(body):
            response = self.search_response(body)
            hits = response["hits"]["hits"]
            if hits[0]["_source"]["dataset_id"] in client.area_ids:
                return response
            # Each branch finds a different unlocated dataset. Both see
            # the same two in the box, so fusion favours those two.
            vector = "nested" in body["query"]["bool"]["must"][0]
            return self.response([hits[int(vector)]["_source"]])

        with patch.object(client, "_search", side_effect=search):
            box = "bbox:120.0000000,23.0000000,121.0000000,24.0000000"
            fused, _ = retrieve(
                client,
                ["降雨"],
                {"place": box},
                [[0.1] * 768],
                2,
            )
        self.assertEqual([hit.id for hit in fused], [self.ids[2], self.ids[0]])

    def test_both_branches_recall_partial_districts_with_unknown_places(self):
        client = self.area_client(unknown=0, inside=3)
        for (flat, _), key, code in zip(
            self.indexed,
            self.ids[:3],
            ("63000020", "63000050", "67000320"),
            strict=True,
        ):
            flat[spatial.TOWNSHIPS] = [code]
            self.bundle.condition_metadata[key]["extent"]["codes"] = (code,)
        client.area_ids = frozenset()
        places = (
            "bbox:121.5640000,25.0330000,121.5650000,25.0340000",
            "bbox:121.5750000,25.0280000,121.5760000,25.0290000",
            "radius:121.5645000,25.0335000,0.100000",
        )
        with patch.object(client, "_search", side_effect=self.search_response):
            for place, branch in product(places, ("lexical", "vector")):
                client.map_area = place.startswith("bbox:")
                client.area_filter = index.area_filter(place)
                vector = [0.1] * 768 if branch == "vector" else None
                hits = client.retrieve(
                    "水質", {"place": place}, branch, vector
                )
                self.assertEqual([self.ids[0]], [key for key, _ in hits])

    def test_whole_town_takes_priority_over_partial_town(self):
        client = self.area_client(unknown=0, inside=1)
        place = "bbox:121.5500000,25.0000000,121.6000000,25.0500000"
        client.area_filter = index.area_filter(place)
        client.map_area = True
        codes = ("63000020", "63000010")
        self.indexed[0][0][spatial.TOWNSHIPS] = list(codes)
        self.bundle.condition_metadata[self.ids[0]]["extent"]["codes"] = codes
        with patch.object(client, "_search", side_effect=self.search_response):
            for branch in ("lexical", "vector"):
                vector = [0.1] * 768 if branch == "vector" else None
                hits = client.retrieve(
                    "水質", {"place": place}, branch, vector
                )
                self.assertEqual([self.ids[0]], [key for key, _ in hits])
