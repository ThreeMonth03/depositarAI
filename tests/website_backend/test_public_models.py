"""Check what the types for the browser can't say.

web/src/generated has all fields of the replies, and web-contract.sh --check
compares them.
"""

import unittest
from types import SimpleNamespace

from pydantic import ValidationError

from depositarai.trace.contract import CaptureChoice
from depositarai.website_backend.public_models import PublicConditionIds
from depositarai.website_backend.public_reply import public_reply
from depositarai.website_backend.visitor_data import read_features


class PublicModelTests(unittest.TestCase):
    def test_literal_search_reaches_the_public_policy(self):
        policy = {
            "available": False,
            "consent_version": "search-trace-v3",
            "retention_days": 7.0,
            **read_features({"WEB_LITERAL_SEARCH": "1"}),
        }
        reply = public_reply("tracePolicy", policy)
        self.assertTrue(reply["features"]["literal_search"])
        self.assertFalse(reply["features"]["ai_summary"])
        self.assertNotIn("ai_services", reply)

    def test_open_page_can_continue_after_sharing_is_refused(self):
        old = {"capture": True, "notice_version": "search-trace-v3"}
        choice = CaptureChoice.model_validate(old)
        self.assertEqual(choice.consent_version, old["notice_version"])
        with self.assertRaises(ValidationError):
            CaptureChoice.model_validate(
                {**old, "consent_version": choice.consent_version}
            )
        session = {
            "token": "a" * 43,
            "version": 0,
            "extensions": 0,
            "expires_in": 1800,
            "max_turns": 20,
            "trace": {
                "enabled": False,
                "shared_search_id": None,
                "consent_version": choice.consent_version,
                "retention_days": 7.0,
                "capture_status": "network_limit",
                "deletion_status": "none",
            },
        }
        reply = public_reply(
            "session", session, request=SimpleNamespace(data=old, headers={})
        )
        self.assertEqual(reply["trace"]["capture_status"], "visitor_limit")
        self.assertNotIn("extensions", reply)
        self.assertEqual(
            reply["trace"]["notice_version"], old["notice_version"]
        )
        self.assertIsNone(reply["trace"]["test_session_id"])
        current = public_reply("session", session)
        self.assertEqual(current["trace"]["capture_status"], "network_limit")
        self.assertEqual(0, current["extensions"])

    def test_condition_id_can_be_omitted_but_cannot_be_null(self):
        model = PublicConditionIds.model_validate({})
        self.assertEqual({}, model.model_dump(mode="json", exclude_unset=True))
        with self.assertRaises(ValidationError):
            PublicConditionIds.model_validate({"time": None})
