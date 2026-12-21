"""Check coverage edits and omission notices through the endpoint."""

import pytest

from search.api.conversation.planner_schema import model_plan_schema
from search.tests.conversation_test_support import (
    ConversationHTTPCase,
    slot_replies,
)

pytestmark = pytest.mark.image


def period(start, end):
    return {"start": start, "end": end}


class GroundedCoverageTurns(ConversationHTTPCase):
    def reply(self, query, proposed="keep", *, quote=None, operation="set"):
        decisions = {
            "time": {
                "operation": operation,
                "source": "turn",
                "text": quote or query,
            }
        }
        self.use_model_output(
            action="refine", topic=None, time=proposed, decisions=decisions
        )
        value = self.send(
            query=query,
            state={
                "topic": "estuary salinity",
                "time": period("1996", "2023"),
            },
        ).json()
        self.assertEqual("ok", value["status"], value)
        return value

    @slot_replies("start", "end")
    def test_keep_does_not_hide_the_written_replacement(self):
        for query, start, end in (
            ("Set coverage from 2008 to 2015", "2008", "2015"),
            ("期間換成 2009–2017 年", "2009", "2017"),
        ):
            with self.subTest(query=query):
                value = self.reply(query, operation="keep")
                self.assertEqual(period(start, end), value["state"]["time"])

    @slot_replies("start", "end")
    def test_closed_range_recovers_either_missing_endpoint(self):
        for query, proposed in (
            ("from 2006 to 2018", period("2006", None)),
            ("2006 年至 2018 年", period(None, "2018")),
        ):
            with self.subTest(query=query):
                value = self.reply(query, proposed)
                self.assertEqual(
                    period("2006", "2018"), value["state"]["time"]
                )

    @slot_replies("single", "not_time")
    def test_range_conflict_is_disclosed_once(self):
        value = self.reply("between 2005 and 2014", period("2005", "2005"))
        self.assertEqual(period("1996", "2023"), value["state"]["time"])
        (notice,) = value["notices"]
        self.assertIn("2005", notice)
        self.assertIn("2014", notice)

    @slot_replies("start", "end")
    def test_explicit_slots_ground_endpoints_outside_the_legacy_quote(self):
        value = self.reply(
            "please use that window; from 2009 to 2017",
            period("2009", "2017"),
            quote="please use that window",
        )
        self.assertEqual(period("2009", "2017"), value["state"]["time"])
        self.assertEqual([], value["notices"])

    @slot_replies("title")
    def test_census_year_stays_in_the_retrieval_subject(self):
        for query in (
            "2012 年工業普查報告",
            "2019 economic census questionnaire",
        ):
            with self.subTest(query=query):
                self.backend.calls.clear()
                self.use_model_output(topic=query, time="keep")
                value = self.send(query=query).json()
                self.assertEqual("ok", value["status"], value)
                self.assertEqual(query, value["state"]["topic"])
                self.assertIsNone(value["state"]["time"])
                for operation, payload, _ in self.backend.calls:
                    if operation == "retrieve":
                        self.assertNotIn("time", payload["conditions"])

    @slot_replies("excluded", "excluded")
    def test_negated_range_is_derived_from_the_written_cue(self):
        value = self.reply("other than 2005 to 2009", period("2005", "2009"))
        self.assertEqual(period("1996", "2023"), value["state"]["time"])
        (notice,) = value["notices"]
        self.assertIn("排除 2005～2009 年", notice)
        for branch in model_plan_schema()["anyOf"]:
            self.assertNotIn("negated_time", branch["properties"])
