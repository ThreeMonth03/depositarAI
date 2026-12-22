"""Pin conversation planning rules through the public turn endpoint."""

import unittest
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from search.api.conversation.check import language as language_check
from search.api.retrieval.engine import RetrievalEngine
from search.api.shared import catalog
from search.api.shared.backend import BackendFailure, BackendTimeout
from search.api.shared.stages import STAGE_TRACE_HEADER
from search.catalog.bundle import CatalogBundle
from search.reranker.contract import rank_scores
from search.trace.replay import _first_failure
from search.web.public_reply import browser_turn
from tests.support.dataset_fixtures import (
    IDS,
    PLAN,
    ConversationFixture,
    ConversationHTTPFixture,
    browse_bundle,
    formats,
    include,
    report,
)

pytestmark = pytest.mark.image

TOPIC = "河堤接縫巡查"
FILE_QUERY = "找可下載 PDF 檔"
MISSING_TOPIC = {
    **PLAN,
    "action": "clarify",
    "topic": None,
    "reason": "missing_topic",
}
TIME = {"start": "1992", "end": "1996"}
COVERAGE = {"start": "1992-01-01", "end": "1996-12-31"}
COUNTY = "county:10017010"


def anchor(key):
    return {"key": key, "source": "turn", "confidence": "verified"}


def decision(operation, text, source="turn"):
    return {"operation": operation, "source": source, "text": text}


def retained_state(place=COUNTY):
    return {
        "topic": TOPIC,
        "place": place,
        "place_anchor": anchor(place),
        "time": TIME,
        "formats": formats(["CSV"]),
        "extensions": formats(["csv"]),
        "unapplied_time": None,
    }


def refinement(*, time=None, time_edit=None, place_edit=None):
    return {
        **PLAN,
        "action": "refine",
        "topic": None,
        "time_op": "set" if time else "keep",
        "time": time,
        "decisions": {
            "subject": decision("keep", "topic", "previous"),
            "time": time_edit or decision("keep", "time", "previous"),
            "format": decision("keep", "formats", "previous"),
            "place": place_edit or decision("keep", "place", "previous"),
        },
    }


class LowScoreBackend(ConversationFixture):
    empty = False

    async def call(self, operation, payload, timeout):
        result = await super().call(operation, payload, timeout)
        if operation == "retrieve" and self.empty:
            return report(
                payload["query"], 0, conditions=payload["conditions"]
            )
        if operation == "rerank":
            return rank_scores([-15.0] * len(payload["passages"]))
        return result


class PlanningRuleTests(unittest.TestCase):
    def setUp(self):
        self.fixture = ConversationHTTPFixture(self, LowScoreBackend())
        self.backend = self.fixture.backend
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )

    def turn(self, query, *, expected_http_status=200, **body):
        self.backend.calls.clear()
        response = self.fixture.turn(query=query, **body)
        self.assertEqual(
            expected_http_status, response.status_code, response.text
        )
        return response.json()

    def traced_turn(self, query, *, expected_http_status=200):
        with patch.dict(self.fixture.headers, {STAGE_TRACE_HEADER: "1"}):
            return self.turn(query, expected_http_status=expected_http_status)

    def calls(self, operation):
        return [
            payload for op, payload, _ in self.backend.calls if op == operation
        ]

    def assert_retrieval(self, reply, conditions):
        self.assertEqual(
            [conditions],
            [payload["conditions"] for payload in self.calls("retrieve")],
        )
        applied = reply["search"]["applied_conditions"]
        if "time" in conditions:
            self.assertEqual(
                conditions["time"],
                {key: applied["time"][key] for key in ("start", "end")},
            )
        else:
            self.assertIsNone(applied["time"])
        self.assertEqual(
            {key: value for key, value in conditions.items() if key != "time"},
            {
                key: value
                for key, value in applied.items()
                if value is not None and key != "time"
            },
        )

    def test_time_relaxation_requires_both_prior_bounds(self):
        for text, start, end, accepted, compiled in (
            ("1994 年", "1994", "1994", False, COVERAGE),
            ("1994 年至 1998 年", "1994", "1998", False, COVERAGE),
            ("1990 年至 1994 年", "1990", "1994", False, COVERAGE),
            ("1994 年起", "1994", None, False, COVERAGE),
            (
                "1990 年起",
                "1990",
                None,
                True,
                {"start": "1990-01-01", "end": None},
            ),
        ):
            with self.subTest(text=text):
                previous = retained_state()
                candidate = {"start": start, "end": end}
                change = decision("relax", text)
                self.backend.plan = refinement(
                    time=candidate, time_edit=change
                )
                reply = self.turn(
                    f"請放寬原先的資料涵蓋期間，改以{text}", state=previous
                )
                self.assertEqual("ok", reply["status"])
                plan = reply["plan"]
                self.assertEqual("refine", plan["action"])
                self.assertEqual(change, plan["decisions"]["time"])
                self.assertEqual(
                    ("set", candidate) if accepted else ("keep", None),
                    (plan["time_op"], plan["time"]),
                )
                self.assertEqual(
                    {**previous, "time": candidate if accepted else TIME},
                    reply["state"],
                )
                self.assert_retrieval(
                    reply,
                    {
                        "time": compiled,
                        "place": COUNTY,
                        "formats": previous["formats"],
                        "extensions": previous["extensions"],
                    },
                )
                self.assertEqual(
                    [] if accepted else [f"未套用的條件：{text}。"],
                    reply["notices"],
                )

    def test_place_relaxation_requires_a_containing_area(self):
        radius = "radius:120.2000000,23.1500000,2.000000"
        for old, text, expected, notices in (
            (
                radius,
                "座標 (23.16, 120.21) 半徑 7 公里內",
                radius,
                ["未套用的條件：座標 (23.16, 120.21) 半徑 7 公里內。"],
            ),
            (
                radius,
                "座標 (23.15, 120.2) 半徑 7 公里內",
                "radius:120.2000000,23.1500000,7.000000",
                [],
            ),
            (
                "region:南部",
                "臺南市",
                "region:南部",
                ["未套用的條件：臺南市。"],
            ),
            ("county:67000360", "臺南市", "county:67000", []),
        ):
            with self.subTest(old=old, text=text):
                previous = retained_state(old)
                self.backend.plan = refinement(
                    place_edit={**decision("relax", text), "role": "area"}
                )
                reply = self.turn(f"請放寬巡查範圍到{text}", state=previous)
                self.assertEqual("ok", reply["status"])
                plan = reply["plan"]
                self.assertEqual("refine", plan["action"])
                self.assertEqual("keep", plan["time_op"])
                self.assertEqual(
                    "relax", plan["decisions"]["place"]["operation"]
                )
                self.assertEqual(text, plan["decisions"]["place"]["text"])
                self.assertEqual(
                    {
                        **previous,
                        "place": expected,
                        **(
                            {"place_source": "text"}
                            if expected.startswith("county:")
                            else {}
                        ),
                        "place_anchor": anchor(expected),
                    },
                    reply["state"],
                )
                self.assert_retrieval(
                    reply,
                    {
                        "time": COVERAGE,
                        "place": expected,
                        "formats": previous["formats"],
                        "extensions": previous["extensions"],
                    },
                )
                self.assertEqual(notices, reply["notices"])

    def test_language_prefix_replaces_include_and_clears_exclude(self):
        previous = {
            **retained_state(),
            "language": formats(["fra"], exclude=["eng", "zho"]),
        }
        self.backend.plan = refinement()
        for language, code in (("英文", "eng"), ("中文", "zho")):
            with self.subTest(language=language):
                reply = self.turn(f"找{language}的{TOPIC}", state=previous)
                self.assertEqual("ok", reply["status"])
                plan = reply["plan"]
                self.assertEqual("refine", plan["action"])
                self.assertEqual("keep", plan["time_op"])
                self.assertEqual(
                    include(code, exclude="clear"), plan["language"]
                )
                self.assertEqual(
                    ["找" + TOPIC],
                    [
                        call["query"]
                        for call in self.calls("conversation_plan")
                    ],
                )
                group = formats([code])
                self.assertEqual(
                    {**previous, "language": group}, reply["state"]
                )
                self.assert_retrieval(
                    reply,
                    {
                        "time": COVERAGE,
                        "place": COUNTY,
                        "formats": previous["formats"],
                        "extensions": previous["extensions"],
                        "language": group,
                    },
                )
                self.assertEqual([], reply["notices"])

    def browse_catalog(self, *, verification_fails=False):
        bundle = browse_bundle()
        for identifier, metadata in bundle.condition_metadata.items():
            metadata["language"] = ["zho" if identifier == IDS[3] else "eng"]
        catalog.clear()
        self.addCleanup(catalog.clear)
        return self.enterContext(
            patch.object(
                CatalogBundle,
                "load",
                side_effect=[OSError("fixture verification failed"), bundle]
                if verification_fails
                else None,
                return_value=bundle,
            )
        )

    def assert_pdf_browse(self, reply, *, code=None):
        self.assertEqual("ok", reply["status"])
        plan = reply["plan"]
        self.assertEqual("new_search", plan["action"])
        self.assertTrue(plan["browse"])
        self.assertIsNone(plan["topic"])
        self.assertEqual(("keep", None), (plan["time_op"], plan["time"]))
        self.assertEqual(include("PDF"), plan["formats"])

        pdf = formats(["PDF"])
        state = {
            "topic": "",
            "browse": True,
            "time": None,
            "formats": pdf,
            "extensions": None,
            "unapplied_time": None,
        }
        applied = {
            "time": None,
            "place": None,
            "formats": pdf,
            "extensions": None,
        }
        ids = [IDS[3], IDS[1], IDS[0], IDS[4]]
        if code:
            self.assertEqual(include(code, exclude="clear"), plan["language"])
            state["language"] = applied["language"] = formats([code])
            ids.remove(IDS[3])  # The newest PDF is labeled zho.
        else:
            self.assertNotIn("language", plan)
        self.assertEqual(state, reply["state"])
        search = reply["search"]
        self.assertEqual("catalog-selection", search["ranking"])
        self.assertEqual(applied, search["applied_conditions"])
        self.assertEqual(ids, [card["dataset_id"] for card in search["cards"]])
        self.assertEqual([], reply["notices"])

    def assert_pdf_search(self, reply, topic):
        self.assertEqual(("ok", "none"), (reply["status"], reply["reason"]))
        plan = reply["plan"]
        self.assertEqual("new_search", plan["action"])
        self.assertFalse(plan.get("browse"))
        self.assertEqual(topic, plan["topic"])
        self.assertEqual(include("PDF"), plan["formats"])
        self.assertEqual(
            {
                "topic": topic,
                "time": None,
                "formats": formats(["PDF"]),
                "extensions": None,
                "unapplied_time": None,
            },
            reply["state"],
        )
        self.assertEqual(topic, reply["retrieval_text"]["query"])
        self.assert_retrieval(reply, {"formats": formats(["PDF"])})
        search = reply["search"]
        self.assertNotEqual("catalog-selection", search["ranking"])
        self.assertEqual(0, search["relevant_count"])
        self.assertTrue(search["cards"])
        self.assertIn(
            "file_browse_verification_unavailable", search["warnings"]
        )
        self.assertEqual(
            f"找到 {len(search['cards'])} 筆資料集。", reply["message"]
        )
        self.assertEqual([], reply["notices"])

    def test_planner_searches_when_literal_verification_is_unknown(self):
        for query, topic in (
            (FILE_QUERY, "可"),
            ("想找可取用的 PDF 文件", "可取用"),
            ("Show any PDF files I can preview", "preview"),
        ):
            with self.subTest(query=query):
                load = self.browse_catalog(verification_fails=True)
                self.backend.plan = MISSING_TOPIC
                reply = self.turn(query)
                self.assertTrue(load.called)
                self.assertEqual(1, len(self.calls("conversation_plan")))
                self.assertEqual(1, len(self.calls("rerank")))
                self.assert_pdf_search(reply, topic)

    def test_recovered_search_applies_extracted_language(self):
        self.browse_catalog(verification_fails=True)
        self.backend.plan = MISSING_TOPIC
        reply = self.turn("找英文的可下載 PDF 檔")
        self.assertEqual("ok", reply["status"])
        self.assertEqual(
            include("eng", exclude="clear"), reply["plan"]["language"]
        )
        language = formats(["eng"])
        self.assertEqual(language, reply["state"]["language"])
        self.assert_retrieval(
            reply, {"formats": formats(["PDF"]), "language": language}
        )
        self.assertEqual([], reply["notices"])

    def test_recovered_search_reports_unapplied_language(self):
        self.browse_catalog(verification_fails=True)
        self.backend.plan = MISSING_TOPIC
        with patch.object(
            language_check,
            "with_dataset_language",
            side_effect=ValidationError.from_exception_data(
                "CatalogConditionPlan", []
            ),
        ):
            reply = self.turn("找英文的可下載 PDF 檔")
        self.assertEqual("ok", reply["status"])
        self.assert_retrieval(reply, {"formats": formats(["PDF"])})
        self.assertEqual(["未套用的條件：英文。"], reply["notices"])

    def test_empty_recovered_search_preserves_warning_for_browser(self):
        self.browse_catalog(verification_fails=True)
        self.backend.empty = True
        self.backend.plan = MISSING_TOPIC
        reply = self.turn("Show any PDF files I can preview")
        self.assertEqual("ok", reply["status"])
        self.assert_retrieval(reply, {"formats": formats(["PDF"])})
        projected = browser_turn(
            {
                "version": 1,
                "result": reply,
                "context_used": {
                    "reference_date": "2024-01-01",
                    "timezone": "Asia/Taipei",
                },
            },
            self.fixture.key_file,
        )
        search = projected["result"]["search"]
        self.assertEqual([], search["cards"])
        self.assertIn(
            "file_browse_verification_unavailable", search["warnings"]
        )

    def test_low_relevance_keeps_search_when_verification_is_unknown(self):
        for query, topic in (
            (FILE_QUERY, "可下載"),
            ("想找可取用的 PDF 文件", "可取用"),
            ("Show any PDF files I can preview", "preview"),
        ):
            with self.subTest(query=query):
                load = self.browse_catalog(verification_fails=True)
                self.backend.plan = {
                    **PLAN,
                    "topic": topic,
                    "formats": include("PDF"),
                }
                reply = self.turn(query)
                self.assertTrue(load.called)
                self.assertEqual(1, len(self.calls("conversation_plan")))
                self.assertEqual(1, len(self.calls("rerank")))
                self.assert_pdf_search(reply, topic)

    def test_catalog_verification_miss_allows_both_browse_paths(self):
        load = self.browse_catalog()
        for plan, retrieves in (
            (MISSING_TOPIC, 0),
            ({**PLAN, "topic": "可下載", "formats": include("PDF")}, 1),
        ):
            with self.subTest(plan=plan):
                self.backend.plan = plan
                reply = self.turn(FILE_QUERY)
                self.assertEqual(1, len(self.calls("conversation_plan")))
                self.assertEqual(retrieves, len(self.calls("retrieve")))
                self.assertEqual(retrieves, len(self.calls("rerank")))
                self.assert_pdf_browse(reply)
        self.assertEqual(1, load.call_count)

    def test_browse_fallback_traces_the_returned_catalog_state(self):
        self.browse_catalog()
        self.backend.plan = {
            **PLAN,
            "topic": "可下載",
            "formats": include("PDF"),
        }
        reply = self.traced_turn(FILE_QUERY)
        self.assertEqual(1, len(self.calls("retrieve")))
        self.assert_pdf_browse(reply)
        self.assertEqual(
            {
                "action": reply["plan"]["action"],
                "has_topic": False,
                "browse": True,
                "outcomes": {"formats": ["filter"]},
            },
            reply["stage_trace"]["planning"]["Commit"],
        )

    def test_planning_backend_failures_keep_replay_attribution(self):
        backend_call = self.backend.call
        for operation, error, stage, status, http_status in (
            ("scope", BackendFailure, "Check", "unavailable", 503),
            ("conversation_plan", BackendFailure, "Propose", "degraded", 200),
            ("conversation_plan", BackendTimeout, "Propose", "degraded", 200),
        ):
            with self.subTest(operation=operation, error=error):

                async def fail(selected, payload, timeout):
                    if selected == operation:
                        raise error("fixture planning failure")
                    return await backend_call(selected, payload, timeout)

                with (
                    patch.object(self.backend, "call", side_effect=fail),
                    self.assertLogs(
                        "search.api.conversation.engine", "WARNING"
                    ),
                ):
                    reply = self.traced_turn(
                        "Find mock pinwheel torque records",
                        expected_http_status=http_status,
                    )
                self.assertEqual(status, reply["status"])
                trace = reply["stage_trace"]
                self.assertEqual("failed", trace["status"][stage])
                self.assertEqual("planning", _first_failure(trace, None))

    def test_place_list_omission_is_traced_with_the_original_notice(self):
        self.backend.plan = {**PLAN, "topic": "紙飛船測試資料"}
        reply = self.traced_turn("查中和區和永和區的紙飛船測試資料")
        self.assertEqual("ok", reply["status"])
        self.assertIsNone(reply["state"].get("place"))
        for place in ("中和區", "永和區"):
            self.assertIn(place, reply["retrieval_text"]["query"])
        self.assertEqual(
            ["未套用的條件：地區（中和區、永和區）。"], reply["notices"]
        )
        self.assertEqual(
            {"place": ["dropped_with_notice"]},
            reply["stage_trace"]["planning"]["Commit"]["outcomes"],
        )

    def test_language_prefix_is_missing_from_pre_planner_browse(self):
        load = self.browse_catalog()
        # Suspected defect (P17): the prefix is dropped silently and the
        # browse returns a PDF in another language.
        reply = self.turn("找英文的 PDF")
        self.assertEqual(1, load.call_count)
        self.assertEqual([], self.calls("conversation_plan"))
        self.assertEqual([], self.calls("retrieve"))
        self.assert_pdf_browse(reply)

    def test_language_prefix_survives_planner_browse_early_return(self):
        load = self.browse_catalog()
        self.backend.plan = MISSING_TOPIC
        reply = self.turn("找英文的可下載 PDF 檔")
        self.assertEqual(1, load.call_count)
        self.assertEqual(
            [FILE_QUERY],
            [call["query"] for call in self.calls("conversation_plan")],
        )
        self.assertEqual([], self.calls("retrieve"))
        self.assert_pdf_browse(reply, code="eng")
