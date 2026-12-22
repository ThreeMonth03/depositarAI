"""Replay written coverage and suffix edits against imperfect fixture plans."""

from unittest.mock import patch

import pytest

from search.api.retrieval.engine import RetrievalEngine
from tests.support.conversation_http import (
    ConversationHTTPCase,
    slot_replies,
)
from tests.support.dataset_fixtures import include

pytestmark = [pytest.mark.web, pytest.mark.web_common]

TOPIC = "coastal bird surveys"
WRONG_TOPIC = "parking permits"
FORMATS = {"mode": "all", "include": ["CSV", "JSON"], "exclude": ["ZIP"]}
SUFFIXES = {"mode": "any", "include": ["txt"], "exclude": ["gz"]}
PLACE = "region:北部"


class MixedConditionTests(ConversationHTTPCase):
    @slot_replies(
        "include_only",
        "excluded",
        variants={
            ("CSV", "November 2021", "2013"): (
                "include_only",
                "excluded",
                "excluded",
            ),
            ("CSV", "2013", "2021"): (
                "include_only",
                "excluded",
                "excluded",
            ),
            ("CSV", "2021年11月", "2013年"): (
                "include_only",
                "excluded",
                "excluded",
            ),
            ("CSV", "2013年", "2021年"): (
                "include_only",
                "excluded",
                "excluded",
            ),
        },
    )
    def test_negated_coverage_is_omitted(self):
        cases = (
            (
                "en-reversed",
                "Find nesting surveys in CSV, leave out November 2021 "
                "through 2013.",
                "2013",
                "2021-11",
            ),
            (
                "en-forward",
                "Find nesting surveys in CSV. Records from 2013 through "
                "2021 should be left out.",
                "2013",
                "2021",
            ),
            (
                "en-upper",
                "Find nesting surveys in CSV, omit everything up to 2013.",
                None,
                "2013",
            ),
            (
                "en-lower",
                "Find nesting surveys in CSV, skip 2021 and later.",
                "2021",
                None,
            ),
            (
                "zh-reversed",
                "找鳥巢調查，只要 CSV，請剔除2021年11月到2013年的資料",
                "2013",
                "2021-11",
            ),
            (
                "zh-forward",
                "找鳥巢調查，CSV 格式，2013年到2021年的觀測請略過",
                "2013",
                "2021",
            ),
            ("zh-upper", "查鳥巢調查 CSV，不含2013年以前的紀錄", None, "2013"),
            ("zh-lower", "查鳥巢調查 CSV，排除2021年以後的資料", "2021", None),
        )
        for variant, query, start, end in cases:
            with self.subTest(variant=variant):
                self.use_model_output(
                    topic="鳥巢調查",
                    time={"start": start, "end": end},
                    formats=include("CSV"),
                )
                reply = self.send(query=query, clarification=True).json()
                self.assertEqual("ok", reply["status"], reply)
                self.assertIsNone(reply["state"]["time"])
                applied = reply["search"]["applied_conditions"]
                self.assertIsNone(applied.get("time"))
                self.assertEqual(["CSV"], applied["formats"]["include"])
                notice = " ".join(reply["notices"])
                for year in {v[:4] for v in (start, end) if v}:
                    self.assertIn(year, notice)
                self.assertIn("排除", notice)
                self.assertNotIn("已改為", notice)

    @slot_replies("start", "include_add", "exclude")
    def test_mixed_edit_preserves_committed_search(self):
        self.enterContext(
            patch.object(RetrievalEngine, "supports_place", True)
        )
        prior = {
            "topic": TOPIC,
            "formats": FORMATS,
            "extensions": SUFFIXES,
            "place": PLACE,
            "time": {"start": "2008", "end": "2011"},
        }
        cases = (
            (
                "en-forward",
                "Set coverage to 2014 through 2019, add .dat, "
                "and skip .svg; under 3 MB.",
                "2019",
                "3 MB",
            ),
            (
                "en-open",
                "Change coverage to 2014 or later; add .dat; omit .svg.",
                None,
                None,
            ),
            (
                "en-confirm",
                "Set the period to May 2019 back to 2014; add .dat; "
                "without .svg.",
                "2019-05",
                None,
            ),
            (
                "zh-forward",
                "期間改為2014年至2019年，加入 .dat 並剔除 .svg；小於 3 MB",
                "2019",
                "3 MB",
            ),
            (
                "zh-open",
                "涵蓋期間改成2014年以後；加上 .dat；不含 .svg",
                None,
                None,
            ),
            (
                "zh-confirm",
                "把期間改為2019年5月回溯至2014年，加入 .dat，略過 .svg",
                "2019-05",
                None,
            ),
        )
        for variant, query, end, omitted in cases:
            with self.subTest(variant=variant):
                self.use_model_output(
                    topic=WRONG_TOPIC,
                    time={"start": "2014", "end": end},
                    formats="clear",
                    extensions="clear",
                )
                if variant.endswith("-confirm"):
                    turn = {"query": "yes", "pending": query}
                else:
                    turn = {"query": query}
                reply = self.send(
                    state=prior, clarification=True, **turn
                ).json()
                self.assert_mixed_edit(reply, end, omitted)

    def assert_mixed_edit(self, reply, end, omitted):
        self.assertEqual("ok", reply["status"], reply)
        state = reply["state"]
        applied = reply["search"]["applied_conditions"]
        self.assertEqual(TOPIC, state["topic"])
        self.assertEqual(TOPIC, reply["retrieval_text"]["query"])
        self.assertEqual(FORMATS, state["formats"])
        self.assertEqual(FORMATS, applied["formats"])
        self.assertEqual(PLACE, state["place"])
        self.assertEqual(PLACE, applied["place"])
        suffixes = SUFFIXES | {
            "include": ["txt", "dat"],
            "exclude": ["gz", "svg"],
        }
        self.assertEqual(suffixes, state["extensions"])
        self.assertEqual(suffixes, applied["extensions"])
        self.assertEqual({"start": "2014", "end": end}, state["time"])
        self.assertEqual("2014-01-01", applied["time"]["start"])
        if end is None:
            self.assertIsNone(applied["time"]["end"])
        else:
            self.assertTrue(applied["time"]["end"].startswith(end))
        if omitted:
            self.assertIn(omitted, " ".join(reply["notices"]))
