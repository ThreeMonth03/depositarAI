"""Verify the conversation replay oracle and its historical digests."""

import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO

import pytest

from tests.support.compare_conversation import (
    _check_results,
    _expectations,
    _outcome_digest,
)

pytestmark = [pytest.mark.web, pytest.mark.web_common]


class ConversationReplayTests(unittest.TestCase):
    def setUp(self):
        self.case = (
            "synthetic-browser/"
            "ordinal_answer_grounds_only_the_selected_format/4"
        )
        expected = _expectations()[self.case]
        self.expected = {self.case: expected}
        self.before = deepcopy(expected["main"])
        self.after = deepcopy(expected["candidate"])

    def assert_replay(self, accepted):
        with redirect_stdout(StringIO()):
            self.assertEqual(
                accepted,
                _check_results(
                    {self.case: self.before},
                    {self.case: self.after},
                    self.expected,
                ),
            )

    def test_accepts_the_reviewed_outcomes(self):
        self.assert_replay(True)

    def test_rejects_wrong_http_status(self):
        self.after["http"] = 500
        self.assert_replay(False)

    def test_rejects_wrong_response_state(self):
        self.after["state"]["time"] = None
        self.assert_replay(False)

    def test_rejects_wrong_committed_state(self):
        self.after["committed"]["formats"] = None
        self.assert_replay(False)

    def test_rejects_wrong_retrieval_topic(self):
        self.after["retrieval"][0][0] = "其他主題"
        self.assert_replay(False)

    def test_rejects_wrong_retrieval_conditions(self):
        self.after["retrieval"][0][1] = {}
        self.assert_replay(False)

    def test_rejects_retrieval_during_clarification(self):
        self.before["retrieval"] = deepcopy(self.after["retrieval"])
        self.assert_replay(False)

    def test_historical_digest_checks_the_entire_baseline_outcome(self):
        expected = self.expected[self.case]
        expected["main_sha256"] = _outcome_digest(expected.pop("main"))
        self.assert_replay(True)
        self.before["http"] = 503
        self.assert_replay(False)
