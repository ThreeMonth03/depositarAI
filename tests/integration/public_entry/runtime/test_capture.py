"""Check search access when consented capture is unavailable."""

from __future__ import annotations

from typing import ClassVar

import pytest

from tests.integration.public_entry.runtime_fixture import (
    PublicEntryRuntimeFixture,
)

pytestmark = pytest.mark.docker(job="entry-policy-runtime")


class PublicEntryTracePolicyTests(PublicEntryRuntimeFixture):
    web_environment: ClassVar[dict[str, str]] = {
        "WEB_SHARED_SEARCHES_ROOT": "/tmp/public-trace-fixture"
    }

    def test_public_gateway_without_persistent_capture_keeps_search(self):
        account = "trace-guest"
        self.assertEqual(self.probe("verify", account)["status"], 200)
        access = self.probe("access", account)
        self.assertEqual(access["status"], 200, access)
        policy = access["value"]["trace_policy"]
        self.assertFalse(policy["available"])
        self.assertEqual(
            "deletion_contact_missing", policy["unavailable_reason"]
        )
        opened = self.probe(
            "session",
            account,
            {"capture": True, "consent_version": policy["consent_version"]},
        )
        self.assertEqual(opened["status"], 200, opened)
        trace = opened["value"]["trace"]
        self.assertFalse(trace["enabled"])
        self.assertIsNone(trace["shared_search_id"])
        self.assertEqual("unavailable", trace["capture_status"])
        response = self.probe(
            "turn", account, {"query": "尋找海岸潮位觀測", "version": 0}
        )
        self.assertEqual(response["status"], 200, response)
        self.assertEqual(response["value"]["version"], 1)
