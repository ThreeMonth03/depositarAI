"""Reject invalid queries before constructing the index client."""

from unittest.mock import patch

from depositarai.api.retrieval import index
from tests.api.retrieval.fixtures.index import IndexCase
from tests.support.dataset_fixtures import CONDITIONS


class IndexBoundaryTests(IndexCase):
    def test_invalid_alternates_cannot_reach_network(self):
        payload = {
            "query": "air quality",
            "top_k": 5,
            "conditions": {},
            "withdrawn": [],
        }
        with patch.object(index, "IndexClient") as client:
            for alternates in (
                "空氣品質",
                ("water",),
                ["空氣品質"] * 2,
                ["空氣品質", "PM2 5", "AQI", "air pollution"],
                ["PM2.5"],
                ["air quality"],
                [1],
                [""],
                ["空氣\u200b品質"],
            ):
                with (
                    self.subTest(alternates=alternates),
                    self.assertRaises(ValueError),
                ):
                    index.retrieve_from_index(
                        {**payload, "alternates": alternates}, None
                    )
            client.assert_not_called()
        self.assertEqual(
            ["空氣品質", "PM2 5"],
            index.checked_alternates(["空氣品質", "PM2 5"], "air quality"),
        )
        forms = ["空氣品質", "PM2 5", "AQI"]
        self.assertEqual(forms, index.checked_alternates(forms, "air quality"))

    def test_invalid_payload_cannot_reach_network(self):
        with patch.object(index, "IndexClient") as client:
            for payload in (
                {},
                {
                    "query": "氣候",
                    "top_k": True,
                    "conditions": CONDITIONS,
                    "withdrawn": [],
                },
                {
                    "query": "氣候",
                    "top_k": 5,
                    "conditions": {"bbox": [0, 0, 1, 1]},
                    "withdrawn": [],
                },
            ):
                with self.assertRaises(ValueError):
                    index.retrieve_from_index(payload, None)
            client.assert_not_called()
