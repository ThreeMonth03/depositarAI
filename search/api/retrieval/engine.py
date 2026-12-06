"""Retrieve verified state and filter candidates before bounded ranking."""

from search.catalog.query import normalize_query

from datetime import date
import time
import unicodedata

from .results import RANKING, ValidatedSearch

from search.planning.predicates import combine, validate_conditions
from search.reranker.contract import (
    RELEVANCE_FLOOR,
    REQUEST_DEADLINE_S,
    passage,
    validate_ranking,
)
from search.eligibility import EligibilityError
from ..shared.admission import Busy, Slots
from ..shared.backend import BackendFailure, BackendTimeout
from ..shared.catalog import withdrawals


def public_conditions(plan):
    value = plan["time"]
    interval = validate_conditions({"time": value})["time"] if value else None
    return {
        "time": {
            "start": date.fromordinal(interval[0]).isoformat()
            if value["start"]
            else None,
            "end": date.fromordinal(interval[1]).isoformat()
            if value["end"]
            else None,
            "field": "data_coverage",
            "relation": "overlaps",
            "endpoints": "inclusive",
        }
        if interval
        else None,
        "place": None,
        "formats": plan["formats"],
        "extensions": plan["extensions"],
    }


def executable_conditions(parsed):
    conditions = {}
    if parsed["time"] is not None:
        conditions["time"] = {
            key: parsed["time"][key] for key in ("start", "end")
        }
    for name in ("formats", "extensions"):
        if parsed[name] is not None:
            conditions[name] = parsed[name]
    validate_conditions(conditions)
    return conditions


_STATES = {"match", "outside", "unknown"}


def _checked_condition_states(response, ids, conditions, manifest_sha256):
    """Accept only complete, self-consistent labels for the asked IDs."""
    if (
        type(response) is not dict
        or set(response) != {"states", "parts", "manifest_sha256"}
        or response["manifest_sha256"] != manifest_sha256
    ):
        raise ValueError("condition metadata identity mismatch")
    states, parts = response["states"], response["parts"]
    if (
        type(states) is not dict
        or type(parts) is not dict
        or set(states) != set(ids)
        or set(parts) != set(ids)
    ):
        raise ValueError("incomplete or invalid condition labels")
    for key in ids:
        state, part = states[key], parts[key]
        if (
            type(state) is not str
            or state not in _STATES
            or type(part) is not dict
            or set(part) != set(conditions)
            or any(
                type(s) is not str or s not in _STATES for s in part.values()
            )
            or combine(part.values()) != state
        ):
            raise ValueError("incomplete or invalid condition labels")
    return states, parts


class RetrievalEngine:
    def __init__(self, backend, settings):
        self.backend, self.settings = backend, settings
        self.retrieval_slots = Slots(2)
        self.rerank_slots = Slots(1)

    def candidate_limit(self, request):
        return (
            max(request.top_k, self.settings.rerank_candidates)
            if self.settings.rerank_enabled
            else request.top_k
        )

    async def retrieve_candidates(self, request, result, call):
        conditions = executable_conditions(result["parsed_conditions"])
        maximum = self.candidate_limit(request)
        envelope = await call(
            "retrieve",
            {
                "query": normalize_query(request.query),
                "top_k": maximum,
                "conditions": conditions,
            },
            25,
        )
        return ValidatedSearch.from_report(
            request.query,
            envelope,
            conditions=conditions,
            manifest_sha256=self.settings.manifest_sha256,
            maximum=maximum,
        )

    async def verify_conditions(self, result, found, call):
        conditions = executable_conditions(result["parsed_conditions"])
        if not conditions:
            result["condition_counts"]["not_checked"] = len(found.rows)
            return found
        ids = [row["dataset_id"] for row in found.rows]
        states, parts = {}, {}
        if ids:
            response = await call(
                "condition_states", {"ids": ids, "conditions": conditions}, 10
            )
            states, parts = _checked_condition_states(
                response, ids, conditions, self.settings.manifest_sha256
            )
        result["_condition_states"] = states
        result["_condition_parts"] = parts
        if "outside" in states.values():
            raise ValueError("index prefilter disagrees with sealed metadata")
        result["applied_conditions"] = result["parsed_conditions"]
        result["filter_scope"] = "index_prefilter"
        for status in states.values():
            result["condition_counts"][status] += 1
        if "unknown" in states.values():
            result["warnings"].append("unknown_condition_results_retained")
        return found

    async def rerank_candidates(self, request, result, found, call):
        """Rerank verified candidates, retaining their order on failure.

        When the reranker reports scores, the IDs reaching the relevance
        floor are kept for ordering; an older reranker leaves them unknown.
        """
        if not self.settings.rerank_enabled or not found.rows:
            return found
        result["rerank_status"] = "fallback"
        try:
            async with self.rerank_slots.claim():
                ranked = await call(
                    "rerank",
                    {
                        "query": unicodedata.normalize("NFKC", request.query),
                        "passages": [passage(row) for row in found.rows],
                    },
                    REQUEST_DEADLINE_S,
                )
            order, scores = validate_ranking(ranked, len(found.rows))
            if scores is not None:
                result["_scores"] = {
                    found.rows[i]["dataset_id"]: score
                    for i, score in enumerate(scores)
                }
                result["_relevant"] = {
                    found.rows[i]["dataset_id"]
                    for i, score in enumerate(scores)
                    if score >= RELEVANCE_FLOOR
                }
            found = ValidatedSearch(
                tuple(found.rows[i] for i in order), found.query_sha256
            )
            result.update(ranking="nvidia-rerank", rerank_status="applied")
        except BackendTimeout:
            result["warnings"].append("rerank_timeout")
        except Busy:
            result["warnings"].append("rerank_busy")
        except (BackendFailure, ValueError, TypeError):
            result["warnings"].append("rerank_unavailable")
        return found

    def without_withdrawn(self, found):
        """Drop withdrawn datasets before conditions and reranking, so no
        card, excerpt, overview or browser export can include them.

        :raises EligibilityError: when the withdrawal list cannot be read.
        """
        withdrawn = withdrawals(self.settings).ids
        if not withdrawn:
            return found
        return ValidatedSearch(
            tuple(
                row for row in found.rows if row["dataset_id"] not in withdrawn
            ),
            found.query_sha256,
        )

    async def search(self, request, request_id):
        start = time.monotonic()
        result = {
            "api_version": "1-draft",
            "request_id": request_id,
            "revision": self.settings.revision,
            "catalog_manifest_sha256": self.settings.manifest_sha256,
            "mode": "ai",
            "status": "ok",
            "decision": "search",
            "cards": [],
            "ranking": RANKING,
            "rerank_status": "not_run"
            if self.settings.rerank_enabled
            else "disabled",
            "candidate_count": 0,
            "warnings": [],
            "timing_ms": {},
            "context_used": None,
            "parsed_conditions": request.conditions.model_dump(),
            "applied_conditions": None,
            "filter_scope": "none",
            "condition_counts": {
                "match": 0,
                "unknown": 0,
                "outside": 0,
                "not_checked": 0,
            },
            "relevant_count": None,
            "rerank_scores": None,
        }

        async def call(stage, payload, timeout):
            clock = time.monotonic()
            try:
                remaining = 120 - (clock - start)
                if remaining <= 0:
                    raise BackendTimeout("request deadline exhausted")
                return await self.backend.call(
                    stage, payload, min(timeout, remaining)
                )
            finally:
                result["timing_ms"][stage] = round(
                    (time.monotonic() - clock) * 1000, 3
                )

        def finish():
            result.pop("_condition_states", None)
            result.pop("_condition_parts", None)
            result.pop("_relevant", None)
            result.pop("_scores", None)
            result["timing_ms"]["total"] = round(
                (time.monotonic() - start) * 1000, 3
            )
            return result

        try:
            async with self.retrieval_slots.claim():
                found = self.without_withdrawn(
                    await self.retrieve_candidates(request, result, call)
                )
        except Busy:
            raise
        except (BackendFailure, ValueError, TypeError, KeyError) as error:
            # An unreadable withdrawal list never serves withdrawn datasets.
            warning = (
                "eligibility_unavailable"
                if isinstance(error, EligibilityError)
                else "retrieval_unavailable"
            )
            result.update(status="unavailable", warnings=[warning])
            return finish()
        result["candidate_count"] = len(found.rows)
        try:
            found = await self.verify_conditions(result, found, call)
        except (BackendFailure, ValueError, TypeError, KeyError):
            result.update(status="unavailable")
            result["warnings"].append("condition_filter_unavailable")
            return finish()
        found = await self.rerank_candidates(request, result, found, call)
        states = result.get("_condition_states", {})
        relevant = result.get("_relevant")

        def weak(row):
            return relevant is not None and row["dataset_id"] not in relevant

        # The described topic comes first: results reaching the relevance
        # floor precede weaker ones. Within each group a confirmed condition
        # match precedes an unconfirmed one, each in ranked order.
        rows = sorted(
            found.rows,
            key=lambda row: (
                weak(row),
                states.get(row["dataset_id"]) == "unknown",
            ),
        )[: request.top_k]
        if relevant is not None:
            result["relevant_count"] = sum(not weak(row) for row in rows)
        self.label_cards(
            result, ValidatedSearch(tuple(rows), found.query_sha256)
        )
        return finish()

    @staticmethod
    def label_cards(result, found):
        """Write the cards with their condition labels and, when the
        reranker reported them, their scores in card order."""
        states = result.get("_condition_states", {})
        parts = result.get("_condition_parts", {})
        result["cards"] = found.cards()
        for card in result["cards"]:
            card["condition_status"] = states.get(
                card["dataset_id"], "not_checked"
            )
            card["condition_parts"] = parts.get(card["dataset_id"], {})
        scores = result.get("_scores")
        if scores is not None:
            result["rerank_scores"] = [
                scores[card["dataset_id"]] for card in result["cards"]
            ]
