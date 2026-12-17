"""Verify the fixture response fields used by the website."""

import json
import math
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

import pytest

from deploy.k3s import shadow
from tests.support.shadow_fixture import export_fixture

pytestmark = [pytest.mark.image, pytest.mark.api_checkout]


class ShadowFixtureTests(unittest.TestCase):
    def test_known_card_response_has_a_finite_turn_time(self):
        output = StringIO()
        with redirect_stdout(output):
            export_fixture()
        fixture = json.loads(output.getvalue())
        identifier = "00000000-0000-4000-8000-000000000101"
        document = next(
            doc
            for doc in fixture["documents"]
            if doc["dataset_id"] == identifier
        )

        with patch.object(
            shadow,
            "search",
            return_value=[{"_id": identifier, "_source": document}],
        ):
            response = shadow.turn(
                None,
                fixture["manifest"],
                shadow.TurnRequest(query=document["title"]),
            ).model_dump()

        self.assertEqual(
            identifier, response["search"]["cards"][0]["dataset_id"]
        )
        self.assertTrue(math.isfinite(response["timing_ms"]["total"]))
