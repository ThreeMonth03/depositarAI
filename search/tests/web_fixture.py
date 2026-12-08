"""CI-only fixtures: real HTTP on both sides, deterministic inference
boundary.
"""

import asyncio
from datetime import date
from pathlib import Path
import os

from search.api.shared.admission import FairQueue
from search.api.shared.backend import BackendFailure, BackendTimeout
from search.api.shared.config import Settings
from search.api.conversation.calendar import (
    calendar_text,
    stated_civil_periods,
)
from search.api.conversation.app import create_app as gpu_app
from search.api.conversation.time import literal_spec, relative_literals
from search.reranker.contract import MODEL_SHA256, PROMPT_SHA256
from search.tests.fixtures import (
    KEY,
    ConversationFixture,
    PLAN,
    include,
    ranked_with_digests,
    report,
)


def key():
    path = Path("/tmp/test-api-key")
    path.write_text(KEY + "\n")
    path.chmod(0o600)
    return path


def _refinement_plan(query):
    result = {**PLAN, "action": "refine", "topic": None}
    if "CSV" in query:
        result.update(formats=include("CSV"))
    elif "2024" in query:
        result.update(time_op="set", time={"start": "2024", "end": "2024"})
    elif "取消時間" in query:
        result.update(time_op="clear")
    return result


def _conversation_plan(payload):
    query = payload["query"]
    clarification = next(
        (
            reason
            for wording, reason in (
                ("附近", "location_not_supported"),
                ("最後更新", "unsupported_condition"),
            )
            if wording in query
        ),
        None,
    )
    if clarification:
        return {
            **PLAN,
            "action": "clarify",
            "topic": None,
            "reason": clarification,
        }
    calendar = calendar_text(query)
    if calendar.lunar_date:
        return {
            **PLAN,
            "action": "refine" if payload["state"]["topic"] else "new_search",
            "topic": None if payload["state"]["topic"] else "澎湖古蹟",
            "time_op": "lunar",
            "lunar_time": {"calendar": "lunar", "text": query},
        }
    if "農曆" in query:
        return {**PLAN, "topic": query}
    relative = relative_literals(query)
    if len(relative) == 1:
        mode, unit, value = literal_spec(relative[0])
        return {
            **PLAN,
            "action": "refine" if payload["state"]["topic"] else "new_search",
            "topic": None if payload["state"]["topic"] else "氣候",
            "time_op": "relative",
            "relative_time": {
                "kind": "relative",
                "mode": mode,
                "unit": unit,
                "value": value,
                "text": relative[0],
            },
        }
    if payload["state"]["topic"]:
        return _refinement_plan(query)
    if "澎湖" in (payload.get("pending") or query):
        return {**PLAN, "topic": "澎湖古蹟"}
    if calendar.exact:
        return {
            **PLAN,
            "time_op": "set",
            "time": {"start": calendar.exact, "end": calendar.exact},
        }
    return PLAN.copy()


# Reranker scores for topics that exercise relevance groups in the browser:
# nothing relevant, or the first two results relevant and the rest weaker.
RELEVANCE_TOPICS = {
    "火星探測影像": lambda i: -10.0 - i,
    "颱風路徑": lambda i: 5.0 - i if i < 2 else -5.0 - i,
}
ORDER_FALLBACK_TOPIC = "排序逾時測試"


def _overview(payload):
    """A checked overview for "颱風路徑"; "摘要失敗" makes the model fail."""
    if "摘要失敗" in payload["query"]:
        raise BackendFailure("overview fixture failure")
    if not payload["query"].startswith("颱風路徑"):
        return {"status": "none", "sentences": [], "model_ms": 1.0}
    return {
        "status": "ok",
        "sentences": [
            {"text": "兩筆資料都整理了颱風路徑的觀測紀錄。", "sources": [1, 2]}
        ],
        "model_ms": 1.0,
    }


def _relevance_plan(payload):
    if payload["state"]["topic"]:
        return None
    topics = (*RELEVANCE_TOPICS, ORDER_FALLBACK_TOPIC)
    topic = next((t for t in topics if t in payload["query"]), None)
    if topic is None:
        return None
    plan = {**PLAN, "topic": topic}
    periods = stated_civil_periods(payload["query"])
    if len(periods) == 1:
        ((start, end),) = periods
        plan.update(
            time_op="set",
            time={
                "start": date.fromordinal(start).isoformat(),
                "end": date.fromordinal(end).isoformat(),
            },
        )
    return plan


# A turn with this text holds the only search slot for HOLD_SECONDS, so a
# browser test can see the plain search a full line answers with.
HOLD = "佔用名額"
HOLD_SECONDS = 6


class Backend(ConversationFixture):
    async def call(self, operation, payload, timeout):
        if operation == "scope" and HOLD in payload["query"]:
            await asyncio.sleep(HOLD_SECONDS)
        if operation == "rerank":
            return await self._rerank(payload, timeout)
        if operation == "conversation_plan" and _relevance_plan(payload):
            return _relevance_plan(payload)
        if operation == "retrieve":
            conditions = payload["conditions"]
            if (conditions.get("time") or {}).get("start") == "2090-01-01":
                return report(payload["query"], 0, conditions=conditions)
        if operation == "conversation_overview":
            return _overview(payload)
        if operation == "scope":
            return {
                "decision": "out_of_scope"
                if "Python" in payload["query"]
                else "search"
            }
        if operation == "conversation_plan":
            return _conversation_plan(payload)
        return await super().call(operation, payload, timeout)

    async def _rerank(self, payload, timeout):
        query = payload["query"]
        if ORDER_FALLBACK_TOPIC in query:
            raise BackendTimeout("reranking fixture timeout")
        score = RELEVANCE_TOPICS.get(query)
        if score is not None:
            return ranked_with_digests(
                [score(i) for i in range(len(payload["passages"]))]
            )
        value = await super().call("rerank", payload, timeout)
        return value | {"_reranker_digests": [MODEL_SHA256, PROMPT_SHA256]}


def conversation():
    path = key()
    return gpu_app(
        Settings(
            "a" * 40,
            "b" * 64,
            Path("/catalog") / ("sha256-" + "1" * 64),
            path,
            True,
            20,
        ),
        Backend(),
        # A short wait, so a turn behind HOLD turns plain within the test.
        queue=FairQueue(wait_seconds=2),
    )


def website():
    from search.web.app import create_app as website_app
    from search.web.upstream import WebSettings

    return website_app(
        WebSettings(
            "http://127.0.0.1:8080",
            "http://conversation-api:8000",
            key(),
            "a" * 40,
            trace_root=(
                Path(os.environ["WEB_TRACE_ROOT"])
                if os.environ.get("WEB_TRACE_ROOT")
                else None
            ),
        )
    )
