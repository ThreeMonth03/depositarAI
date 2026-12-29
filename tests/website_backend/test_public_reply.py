"""Check what the website exposes in live and recovered replies."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx

from depositarai.api.conversation.changes import condition_changes
from depositarai.api.conversation.wire.public_replies import OverviewResponse
from depositarai.api.conversation.wire.types import SearchState
from depositarai.website_backend.app import create_app
from depositarai.website_backend.origin import OPERATOR_PREFIX
from depositarai.website_backend.public_models import PublicConditionEditor
from depositarai.website_backend.public_reply import (
    data_version,
    filter_headers,
)
from depositarai.website_backend.sessions import Sessions
from depositarai.website_backend.upstream import UpstreamError
from tests.support.asgi_client import ASGITestClient
from tests.support.dataset_fixtures import IDS, formats
from tests.support.web_support import (
    ORIGIN,
    SETTINGS,
    BrowserTurnResponse,
    FakeUpstream,
    plain_search,
)


class PublicReplyUpstream(FakeUpstream):
    async def turn(self, *args: Any, **kwargs: Any):
        result = await super().turn(*args, **kwargs)
        result.timing_ms = {"total": 12, "planning": 9}
        if result.status in {"ok", "degraded"}:
            result.search = plain_search()
            result.search.warnings = [
                "rerank_busy",
                "rerank_timeout",
                "rerank_unavailable",
                "nvidia-rerank",
            ]
        return result

    async def overview(self, _payload: dict[str, Any], **_kwargs: Any):
        return OverviewResponse(
            status="ok",
            sentences=[{"text": "資料集說明。", "sources": [1]}],
            revision="b" * 40,
            timing_ms={"generation": 12},
        )


class PublicReplyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.key = "1" * 64
        self.key_file = Path(temporary.name) / "key"
        self.key_file.write_text(self.key)
        self.key_file.chmod(0o600)
        settings = replace(SETTINGS, key_file=self.key_file)
        self.store, self.upstream = Sessions(), PublicReplyUpstream()
        self.client = ASGITestClient(
            create_app(settings, self.upstream, self.store)
        )
        self.addCleanup(self.client.close)
        self.origin = {"Origin": ORIGIN}
        session = self.client.post(
            "/api/session", json={}, headers=self.origin
        )
        self.assertEqual(session.status_code, 200)
        self.token = session.json()["token"]
        self.headers = {
            **self.origin,
            "Authorization": "Bearer " + self.token,
            "X-Search-Turn": "0:" + "c" * 32,
        }
        self.opened_session = session

    def test_new_session_uses_public_fields(self):
        self.assertEqual(
            set(self.opened_session.json()),
            {
                "token",
                "version",
                "expires_in",
                "max_turns",
                "trace",
            },
        )
        self.assertNotIn("X-BFF-Revision", self.opened_session.headers)

    def test_extension_counts_require_session_format_two(self):
        accept = {"Accept": "application/json; depositar-session=2"}
        opened = self.client.post(
            "/api/session", json={}, headers={**self.origin, **accept}
        )
        self.assertEqual(0, opened.json()["extensions"])
        self.assert_public_turn(self.post_turn())
        headers = {**self.origin, "Authorization": "Bearer " + self.token}
        old = self.client.get("/api/session", headers=headers)
        self.assertNotIn("extensions", old.json()["resume"])
        new = self.client.get("/api/session", headers={**headers, **accept})
        self.assertEqual(0, new.json()["resume"]["extensions"])

    def post_turn(self, *, path: str = "/api/turn"):
        return self.client.post(
            path,
            json={"query": "河川水質", "version": 0},
            headers=self.headers,
        )

    def assert_public_turn(self, response: httpx.Response):
        self.assertEqual(response.status_code, 200, response.text)
        value = response.json()
        self.assertEqual(
            set(value),
            {"version", "result", "context_used", "trace", "interaction"}
            | (
                {"condition_editor", "condition_tools", "search_versions"}
                if value["result"]["status"] == "ok"
                else set()
            ),
        )
        result = value["result"]
        self.assertEqual(
            set(result),
            {
                "status",
                "message",
                "state",
                "search",
                "timing_ms",
                "notices",
            },
        )
        self.assertEqual(result["timing_ms"], {"total": 12})
        search = result["search"]
        self.assertEqual(
            set(search),
            {
                "cards",
                "warnings",
                "parsed_conditions",
                "applied_conditions",
                "condition_counts",
                "relevant_count",
                "data_version",
            },
        )
        self.assertEqual(search["warnings"], ["rerank_fallback"])
        version = data_version("b" * 64, self.key)
        self.assertEqual(search["data_version"], version)
        self.assertNotIn("X-BFF-Revision", response.headers)
        self.assertNotIn("X-Search-Condition-Editor", response.headers)
        self.assertEqual(
            value.get("condition_editor"), value.get("condition_tools")
        )
        return value

    def test_recovery_hides_internal_fields_like_a_live_reply(self):
        live = self.assert_public_turn(self.post_turn())
        session = self.store.get(self.token)
        stored = session.saved_reply
        self.assertIn("revision", stored.result)
        stored.result["state"]["formats"]["worker_name"] = "internal"
        stored.context_used["internal_clock"] = "internal"
        recovered = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(self.assert_public_turn(recovered), live)
        self.assertEqual(len(self.upstream.calls), 1)

    def test_operator_editor_header(self):
        response = self.post_turn(path=OPERATOR_PREFIX + "/api/turn")
        self.assertEqual(response.status_code, 200)
        self.assertIn("X-Search-Condition-Editor", response.headers)
        self.assertNotIn("condition_editor", response.json())

    def test_recovery_maps_rerank_timeout_and_hides_incomplete_identity(self):
        self.post_turn().raise_for_status()
        search = self.store.get(self.token).saved_reply.result["search"]
        search.pop("catalog_manifest_sha256")
        search["data_version"] = "data-" + "c" * 24
        search["warnings"] = ["rerank_timeout"]
        recovered = self.client.get("/api/session", headers=self.headers)
        public = recovered.raise_for_status().json()["result"]["search"]
        self.assertNotIn("data_version", public)
        self.assertEqual(public["warnings"], ["rerank_fallback"])

    def test_public_recovery_projects_catalog_groups_and_facet_values(self):
        live = self.post_turn()
        self.assert_public_turn(live)
        tools = live.json()["condition_editor"]
        self.assertEqual(4, tools["max_catalog_values"])
        self.assertEqual((1600, 2100), (tools["min_year"], tools["max_year"]))
        stored = self.store.get(self.token).saved_reply.result
        group = formats(["英文"])
        stored["state"]["language"] = {**group, "internal": "omit"}
        search = stored["search"]
        search["parsed_conditions"]["language"] = group
        search["facets"] = {
            "language": [{"value": "英文", "count": 1, "internal": "omit"}],
            "internal": [{"value": "omit", "count": 1}],
        }
        card = {
            "dataset_id": IDS[0],
            "title": "Fixture dataset",
            "url": f"https://data.depositar.io/dataset/{IDS[0]}",
            "snippet": "",
            "organization_title": "",
            "resource_formats": [],
            "temporal_coverage": {
                "start": None,
                "end": None,
                "status": "absent",
            },
            "resource_context": [],
            "condition_status": "match",
            "condition_parts": {},
        }
        search["cards"] = [
            {
                **card,
                "condition_parts": {"language": "match"},
                "inferred_language": "eng",
            },
            {
                **card,
                "dataset_id": IDS[1],
                "url": f"https://data.depositar.io/dataset/{IDS[1]}",
                "language": ["eng", "nld"],
            },
        ]
        response = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(200, response.status_code, response.text)
        public = response.json()["result"]
        self.assertEqual(group, public["state"]["language"])
        self.assertEqual(
            group, public["search"]["parsed_conditions"]["language"]
        )
        self.assertEqual(
            {"language": [{"value": "英文", "count": 1}]},
            public["search"]["facets"],
        )
        self.assertEqual(
            "match",
            public["search"]["cards"][0]["condition_parts"]["language"],
        )
        self.assertEqual(
            "eng", public["search"]["cards"][0]["inferred_language"]
        )
        self.assertEqual(
            ["eng", "nld"], public["search"]["cards"][1]["language"]
        )

    def test_the_changes_of_a_follow_up_reach_the_browser(self):
        self.assert_public_turn(self.post_turn())
        stored = self.store.get(self.token).saved_reply.result
        self.assertNotIn("changes", stored)
        before = {"topic": "氣候", "formats": formats(["PDF"])}
        after = {"topic": "氣候", "formats": formats(["CSV"])}
        changes = condition_changes(
            SearchState.model_validate(before),
            SearchState.model_validate(after),
        )
        stored["changes"] = changes.model_dump()
        response = self.client.get("/api/session", headers=self.headers)
        public = response.json()["result"]["changes"]
        self.assertEqual(["added", "removed", "kept"], list(public))
        self.assertEqual(formats(["CSV"]), public["added"]["formats"])
        self.assertEqual(formats(["PDF"]), public["removed"]["formats"])
        self.assertIsNone(public["kept"]["formats"])
        self.assertNotIn("topic", public["added"])

    def test_missing_data_version_does_not_expose_private_identity(self):
        self.key_file.unlink()
        response = self.post_turn()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("X-BFF-Revision", response.headers)
        result = response.json()["result"]
        self.assertNotIn("revision", result)
        self.assertNotIn("data_version", result["search"])
        self.assertNotIn("catalog_manifest_sha256", result["search"])
        self.assertNotIn("filter_scope", result["search"])

    def test_degraded_and_operator_replies_have_their_own_contracts(self):
        self.upstream.status = "degraded"
        private_session = self.client.post(
            OPERATOR_PREFIX + "/api/session", json={}, headers=self.origin
        )
        self.assertEqual(private_session.json()["revision"], "a" * 40)
        private = self.post_turn(path=OPERATOR_PREFIX + "/api/turn")
        self.assertEqual(private.headers["X-BFF-Revision"], "a" * 40)
        result = BrowserTurnResponse.model_validate(private.json()["result"])
        self.assertEqual(result.revision, "b" * 40)
        self.assertEqual(result.timing_ms["planning"], 9)
        self.assertEqual(result.search.ranking, "opensearch-haystack-rrf")
        self.assertEqual(result.search.catalog_manifest_sha256, "b" * 64)
        reply = self.client.get("/api/session", headers=self.headers)
        self.assertEqual(
            self.assert_public_turn(reply)["result"]["status"], "degraded"
        )
        self.assertEqual(reply.json()["result"]["message"]["code"], "degraded")

    def test_errors_and_overview_have_only_browser_fields(self):
        invalid = self.client.post("/api/turn", json={}, headers=self.headers)
        self.assertEqual(
            invalid.json(), {"error": {"code": "invalid_request"}}
        )
        self.upstream.error = UpstreamError()
        failure = self.post_turn()
        self.assertEqual(failure.status_code, 503)
        self.assertEqual(
            failure.json()["error"], {"code": "upstream_unavailable"}
        )
        self.assertEqual(set(failure.json()), {"error", "trace"})
        self.upstream.error = None
        self.assert_public_turn(self.post_turn())
        session = self.store.get(self.token)
        from depositarai.api.conversation.wire.public_replies import (
            OverviewRequest,
        )

        session.overview = OverviewRequest(
            query="河川水質",
            catalog_manifest_sha256="b" * 64,
            dataset_ids=["11111111-1111-1111-1111-111111111111"],
        )
        session.overview_version = 1
        session.previous_dataset_ids = tuple(session.overview.dataset_ids)
        summary = self.client.post(
            "/api/overview", json={"version": 1}, headers=self.headers
        )
        self.assertEqual(
            summary.json(),
            {
                "version": 1,
                "overview": {
                    "status": "ok",
                    "sentences": [{"text": "資料集說明。", "sources": [1]}],
                },
            },
        )

    def test_data_version_binds_the_catalog_and_service_key(self):
        version = data_version("b" * 64, self.key)
        self.assertRegex(version, r"^data-[0-9a-f]{24}$")
        self.assertNotEqual(version, data_version("c" * 64, self.key))
        self.assertNotEqual(version, data_version("b" * 64, "2" * 64))
        self.assertIsNone(data_version("development", self.key))

    def test_condition_tool_body_keeps_only_browser_fields(self):
        value = {
            "ids": {"time": "a" * 64, "revision": "internal"},
            "formats": ["CSV"],
            "min_year": 1600,
            "max_year": 2100,
            "max_formats": 4,
        }
        public = PublicConditionEditor.model_validate(value).model_dump(
            exclude_unset=True
        )
        self.assertEqual({"time": "a" * 64}, public["ids"])
        headers = {
            "x-search-condition-editor": "{}",
            "x-bff-revision": "internal",
            "retry-after": "2",
        }
        filter_headers(headers)
        self.assertEqual({"retry-after": "2"}, headers)
