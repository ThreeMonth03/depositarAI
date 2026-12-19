"""Replay independently grounded condition and topic turns through the API."""

from unittest.mock import patch

from search.api.retrieval.engine import RetrievalEngine
from search.tests.conversation_test_support import ConversationHTTPCase
from search.tests.fixtures import include
from search.tests.test_conversation_decisions import coverage, decision


def decisions(topic, *, date, file, place):
    return {
        "subject": decision(
            "set" if topic else "keep",
            topic or "topic",
            source="turn" if topic else "previous",
        ),
        "time": date,
        "format": file,
        "place": place,
    }


def foreign_decision(operation, place):
    if operation == "keep":
        return decision("keep", "place", source="previous")
    if operation == "set":
        return decision("set", place, reference="unresolved", role="area")
    return decision("clear", place)


class ConditionRoundTwoTests(ConversationHTTPCase):
    def setUp(self):
        super().setUp()
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )

    def planned_turn(self, query, previous=None, **fields):
        self.use_model_output(**fields)
        request = {}
        if previous:
            request.update(
                state=previous["state"],
                previous_search=previous["retrieval_text"],
            )
        response = self.send(query=query, **request)
        self.assertEqual(200, response.status_code, response.text)
        result = response.json()
        self.assertEqual("ok", result["status"], result)
        return result

    def test_home_page_switch_recovers_the_written_subject(self):
        for (
            first_query,
            first_topic,
            period,
            region,
            second_query,
            topic,
            city,
        ) in (
            (
                "Find northern Taiwan soil samples for 2024, CSV only.",
                "northern Taiwan soil samples",
                coverage("2024"),
                "northern Taiwan",
                "Find Taipei City river water quality monitoring data for "
                "2024, CSV only.",
                "river water quality monitoring",
                "Taipei City",
            ),
            (
                "找北部從 2020 到 2025 年的土壤樣本 CSV",
                "土壤樣本",
                {"start": "2020", "end": "2025"},
                "北部",
                "找 2024 年臺北市的河川水質監測 CSV",
                "河川水質監測",
                "臺北市",
            ),
        ):
            first = self.planned_turn(
                first_query,
                topic=first_topic,
                time=period,
                formats=include("CSV"),
                decisions=decisions(
                    first_topic,
                    date=decision(
                        "set",
                        "2020 到 2025 年" if region == "北部" else "2024",
                    ),
                    file=decision("set", "CSV"),
                    place=decision(
                        "set", region, reference="named", role="area"
                    ),
                ),
            )
            self.assertEqual(
                "region:北部", first["search"]["applied_conditions"]["place"]
            )
            for action, proposed, role in (
                ("refine", None, None),
                ("refine", None, "preference"),
                ("refine", None, "area"),
                (
                    "refine",
                    "河川水質監測"
                    if city == "Taipei City"
                    else "rail schedules",
                    "area",
                ),
                (
                    "new_search",
                    "臺北市 河川水質監測"
                    if city == "Taipei City"
                    else "rail schedules",
                    "area",
                ),
            ):
                with self.subTest(
                    query=second_query,
                    proposed=proposed,
                    action=action,
                    role=role,
                ):
                    fields = {}
                    if role:
                        fields["decisions"] = decisions(
                            None,
                            date=decision("keep", "2024"),
                            file=decision("keep", "CSV"),
                            place=decision(
                                "set", city, reference="named", role=role
                            ),
                        )
                    reply = self.planned_turn(
                        second_query,
                        first,
                        action=action,
                        topic=proposed,
                        **fields,
                    )
                    applied = reply["search"]["applied_conditions"]
                    self.assertEqual("new_search", reply["plan"]["action"])
                    self.assertEqual(topic, reply["state"]["topic"])
                    self.assertEqual(topic, reply["retrieval_text"]["query"])
                    self.assertEqual(coverage("2024"), reply["state"]["time"])
                    self.assertEqual("2024-01-01", applied["time"]["start"])
                    self.assertEqual("2024-12-31", applied["time"]["end"])
                    self.assertIn(
                        applied["place"],
                        {f"county:{63000}", f"prefer:{63000}"},
                    )
                    self.assertEqual(["CSV"], applied["formats"]["include"])

    def test_foreign_place_switch_never_carries_the_prior_county(self):
        for first_query, first_topic, old_place, query, topic, place in (
            (
                "Find Hsinchu City noise measurements",
                "noise measurements",
                "Hsinchu City",
                "Find Portugal cork export data for 2017 in CSV.",
                "Portugal cork export",
                "Portugal",
            ),
            (
                "找新竹市的噪音監測",
                "噪音監測",
                "新竹市",
                "找葡萄牙的軟木出口資料，2017 年，CSV",
                "葡萄牙的軟木出口",
                "葡萄牙",
            ),
        ):
            first = self.planned_turn(
                first_query,
                topic=first_topic,
                decisions=decisions(
                    first_topic,
                    date=decision("clear", first_topic),
                    file=decision("clear", first_topic),
                    place=decision(
                        "set", old_place, reference="named", role="preference"
                    ),
                ),
            )
            for action, proposed, operation in (
                ("refine", None, None),
                (
                    "new_search",
                    "出口 葡萄牙" if place == "Portugal" else "cork exports",
                    None,
                ),
                ("refine", None, "clear"),
                ("refine", None, "keep"),
                ("refine", None, "set"),
            ):
                with self.subTest(
                    query=query, action=action, operation=operation
                ):
                    fields = {}
                    if operation:
                        fields["decisions"] = decisions(
                            None,
                            date=decision("keep", "2017"),
                            file=decision("keep", "CSV"),
                            place=foreign_decision(operation, place),
                        )
                    result = self.planned_turn(
                        query, first, action=action, topic=proposed, **fields
                    )
                    self.assertEqual("new_search", result["plan"]["action"])
                    self.assertEqual(topic, result["state"]["topic"])
                    self.assertIsNone(result["state"].get("place"))
                    self.assertEqual(coverage("2017"), result["state"]["time"])
                    self.assertEqual(
                        ["CSV"], result["state"]["formats"]["include"]
                    )
