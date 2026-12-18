"""Validate a two-turn browser session from the release probe namespace."""

import math
import re
import time
from contextlib import ExitStack
from importlib import import_module
from urllib.parse import urlsplit


class WebAcceptance:
    """Run the fixed probe with models from the web image."""

    def __init__(
        self,
        revision,
        bundle_id,
        manifest,
        *,
        request,
        check_website,
        check_assets,
        acceptance_stage,
        emit,
        remaining,
        current_observations,
        interaction_matches_result,
        require_interaction,
        busy_seconds,
        capacity_retries,
        busy_retry_seconds,
        rerank_fallbacks,
    ):
        from search.api.retrieval.schemas import ContextUsed

        self.request = request
        self.check_website = check_website
        self.check_assets = check_assets
        self.acceptance_stage = acceptance_stage
        self.emit = emit
        self.remaining = remaining
        self.current_observations = current_observations
        self.interaction_matches_result = interaction_matches_result
        self.require_interaction = require_interaction
        self.busy_seconds = busy_seconds
        self.capacity_retries = capacity_retries
        self.busy_retry_seconds = busy_retry_seconds
        self.rerank_fallbacks = rerank_fallbacks
        self.revision = revision
        self.manifest = manifest
        self.report = {
            "schema_version": 1,
            "revision": revision,
            "bundle_id": bundle_id,
            "manifest_sha256": manifest,
            "website_ready": False,
            "two_turn_search_verified": False,
            "session_reset_verified": False,
            "search_quality_verified": False,
            "turns": [],
            "overview": None,
            "code": "web_probe_failed",
        }

        try:
            from search.api.conversation.turn_replies import (
                BrowserTurnResponse,
            )
        except ModuleNotFoundError as error:
            if error.name != "search.api.conversation.turn_replies":
                raise
            # Gateway recovery can probe older images built before the split.
            legacy = import_module("search.api.conversation.contract")
            BrowserTurnResponse = legacy.BrowserTurnResponse
            MAX_OVERVIEW_DATASETS = legacy.MAX_OVERVIEW_DATASETS
            OverviewSentence = legacy.OverviewSentence
        else:
            from search.api.conversation.public_replies import (
                MAX_OVERVIEW_DATASETS,
                OverviewSentence,
            )
        self.browser_turn = BrowserTurnResponse
        self.context_used = ContextUsed
        self.overview_sentence = OverviewSentence
        self.max_overview_datasets = MAX_OVERVIEW_DATASETS

    def check(self):
        """Emit a bounded report after the browser acceptance sequence."""
        try:
            self.run()
        except Exception:  # noqa: BLE001
            # Emit the bounded failure report for any acceptance error.
            pass
        self.emit(self.report)

    @staticmethod
    def no_capture(value):
        # The probe leaves test traces disabled.
        return (
            type(value) is dict
            and value.get("enabled") is False
            and value.get("test_session_id") is None
            and value.get("capture_status") == "disabled"
            and value.get("deletion_status") == "none"
        )

    def cleared(self, value, *, known=True):
        return (
            type(value) is dict
            and set(value) == {"status", "trace"}
            and value["status"] == "cleared"
            and (
                self.no_capture(value["trace"])
                if known
                else value["trace"] is None or self.no_capture(value["trace"])
            )
        )

    def session(self):
        value = self.request("POST", "/api/session", payload={})
        if (
            type(value) is not dict
            or set(value)
            != {
                "token",
                "version",
                "expires_in",
                "max_turns",
                "revision",
                "trace",
            }
            or not self.no_capture(value["trace"])
            or type(value["token"]) is not str
            or re.fullmatch(r"[A-Za-z0-9_-]{43}", value["token"]) is None
            or type(value["version"]) is not int
            or value["version"] != 0
            or type(value["expires_in"]) is not int
            or not 1 <= value["expires_in"] <= 3600
            or type(value["max_turns"]) is not int
            or not 2 <= value["max_turns"] <= 20
            or value["revision"] != self.revision
        ):
            raise ValueError("session")
        return value["token"]

    @staticmethod
    def capacity_limited(result):
        # Live searches may fill the line; the website then answers with a
        # degraded plain search that ran no model and kept the conditions. The
        # other release may also hold the shared reranker past the API's own
        # bounded retries; the ranking then falls back as busy. Any other
        # fallback is a failure of this release and is not sent again.
        if result.status == "degraded":
            return True
        search = result.search
        return (
            search is not None
            and search.rerank_status == "fallback"
            and {w for w in search.warnings if w.startswith("rerank_")}
            == {"rerank_busy"}
        )

    def turn(self, token, query, version, filtered):
        # A turn limited by capacity is sent again, within the busy wait and
        # turn budget; the accepted turn must still be ranked.
        observations = self.current_observations()
        tick = time.monotonic()
        busy_until, retries = tick + self.busy_seconds, self.capacity_retries
        fields = {"version", "result", "context_used", "trace"}
        if self.require_interaction:
            fields.add("interaction")
        while True:
            observations.pop("rerank_fallback", None)
            value = self.request(
                "POST",
                "/api/turn",
                token=token,
                payload={
                    "query": query,
                    "version": version,
                    "top_k": 3,
                    "timezone": "Asia/Taipei",
                },
                timeout=130,
                busy=True,
            )
            if (
                type(value) is not dict
                or set(value) != fields
                or not self.no_capture(value["trace"])
                or type(value["version"]) is not int
                or value["version"] != version + 1
            ):
                raise ValueError("turn")
            result = self.browser_turn.model_validate(value["result"])
            if (
                self.require_interaction
                and not self.interaction_matches_result(
                    value["interaction"],
                    value["result"],
                )
            ):
                raise ValueError("turn")
            search = getattr(result, "search", None)
            if search is not None and search.rerank_status == "fallback":
                observations["rerank_fallback"] = next(
                    (
                        code
                        for code in self.rerank_fallbacks
                        if code in search.warnings
                    ),
                    "other",
                )
            if (
                not self.capacity_limited(result)
                or not retries
                or time.monotonic() >= busy_until
            ):
                break
            version, retries = value["version"], retries - 1
            time.sleep(self.remaining(self.busy_retry_seconds))
        context = self.context_used.model_validate(value["context_used"])
        search = result.search
        if (
            context.timezone != "Asia/Taipei"
            or result.status != "ok"
            or result.reason != "none"
            or result.revision != self.revision
            or not result.state.topic
            or search is None
            or search.status != "ok"
            or search.revision != self.revision
            or search.catalog_manifest_sha256 != self.manifest
            or search.mode != "ai"
            or search.decision != "search"
            or search.filter_scope
            != ("index_prefilter" if filtered else "none")
            or search.ranking != "nvidia-rerank"
            or search.rerank_status != "applied"
            or search.context_used != context
            or not 1 <= len(search.cards) <= 3
            or not len(search.cards) <= search.candidate_count <= 20
            or any(
                card.rank != index
                for index, card in enumerate(search.cards, 1)
            )
            or len({card.dataset_id for card in search.cards})
            != len(search.cards)
            or (search.applied_conditions is None) == filtered
            or search.parsed_conditions is None
            or any(
                not math.isfinite(n) or n < 0
                for n in result.timing_ms.values()
            )
            or any(
                not math.isfinite(n) or n < 0
                for n in search.timing_ms.values()
            )
        ):
            raise ValueError("search_contract")
        if any(
            re.fullmatch(
                r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", card.dataset_id
            )
            is None
            or urlsplit(card.url).scheme != "https"
            or urlsplit(card.url).netloc != "data.depositar.io"
            or not urlsplit(card.url).path.startswith("/dataset/")
            or not urlsplit(card.url).path.removeprefix("/dataset/")
            or urlsplit(card.url).query
            or urlsplit(card.url).fragment
            for card in search.cards
        ):
            raise ValueError("card_identity")
        self.report["turns"].append(
            {
                "version": version + 1,
                "cards": len(search.cards),
                "elapsed_ms": round((time.monotonic() - tick) * 1000, 3),
            }
        )
        return result, version + 1

    def overview(self, token, version, result):
        # The model may return "none". Without relevant cards, the website
        # must refuse the request.
        cited = min(
            result.search.relevant_count or 0, self.max_overview_datasets
        )
        tick = time.monotonic()
        if not cited:
            if self.request(
                "POST",
                "/api/overview",
                token=token,
                expected=409,
                payload={"version": version},
                busy=True,
            ) != {"error": {"code": "overview_unavailable"}}:
                raise ValueError("overview_refusal")
            status, sentences = "not_relevant", []
        else:
            value = self.request(
                "POST",
                "/api/overview",
                token=token,
                payload={"version": version},
                timeout=45,
                busy=True,
            )
            if (
                type(value) is not dict
                or set(value) != {"version", "overview"}
                or type(value["version"]) is not int
                or value["version"] != version
                or type(value["overview"]) is not dict
                or set(value["overview"]) != {"status", "sentences"}
                or value["overview"]["status"] not in {"ok", "none"}
                or type(value["overview"]["sentences"]) is not list
                or not len(value["overview"]["sentences"]) <= 3
                or (value["overview"]["status"] == "ok")
                != bool(value["overview"]["sentences"])
            ):
                raise ValueError("overview")
            status = value["overview"]["status"]
            sentences = [
                self.overview_sentence.model_validate(item)
                for item in value["overview"]["sentences"]
            ]
            if any(max(item.sources) > cited for item in sentences):
                raise ValueError("overview_sources")
        self.report["overview"] = {
            "status": status,
            "sentences": len(sentences),
            "elapsed_ms": round((time.monotonic() - tick) * 1000, 3),
        }

    @staticmethod
    def csv_only(value):
        # "CSV" alone is an include-any group with no exclusions.
        return value is not None and (
            value.mode,
            value.include,
            value.exclude,
        ) == ("any", ["CSV"], [])

    def cleanup_session(self, token, *, check=False):
        with self.acceptance_stage("cleanup"):
            value = self.request("DELETE", "/api/session", token=token)
            if check and not self.cleared(value, known=False):
                raise ValueError("cleanup")

    def verify_refinement(self, first, second):
        if (
            first.state.formats is not None
            or first.state.time is not None
            or first.state.unapplied_time is not None
            or second.state.topic != first.state.topic
            or second.state.time != first.state.time
            or second.state.unapplied_time != first.state.unapplied_time
            or not self.csv_only(second.state.formats)
            or not self.csv_only(second.search.applied_conditions.formats)
            or any(
                card.condition_status != "match"
                for card in second.search.cards
            )
        ):
            raise ValueError("refinement")

    def run(self):
        with ExitStack() as sessions:
            with self.acceptance_stage("first_turn"):
                self.check_website()
                if self.request("GET", "/healthz") != {"status": "ok"}:
                    raise ValueError("website_health")
                self.check_assets()
                self.report["website_ready"] = True
                token = self.session()
                sessions.callback(self.cleanup_session, token, check=True)
                first, version = self.turn(
                    token, "尋找公開的降雨資料集", 0, False
                )
            with self.acceptance_stage("overview"):
                self.overview(token, version, first)
            with self.acceptance_stage("second_turn"):
                second, version = self.turn(token, "CSV", version, True)
                self.verify_refinement(first, second)
                self.report["two_turn_search_verified"] = True
            with self.acceptance_stage("reset"):
                if not self.cleared(
                    self.request("DELETE", "/api/session", token=token)
                ):
                    raise ValueError("reset")
                # Reject the old token before it can reach GPU inference.
                if self.request(
                    "POST",
                    "/api/turn",
                    token=token,
                    expected=410,
                    payload={
                        "query": "尋找公開的降雨資料集",
                        "version": version,
                    },
                ) != {"error": {"code": "session_expired"}}:
                    raise ValueError("reset_old_token")
                replacement = self.session()
                sessions.callback(self.cleanup_session, replacement)
                if replacement == token:
                    raise ValueError("session_reuse")
        self.report["session_reset_verified"] = True
        self.report["code"] = "ready"
