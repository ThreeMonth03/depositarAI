"""Deterministic dataset reports and backend doubles shared by CPU tests."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, NamedTuple
from unittest.mock import create_autospec

from depositarai.api.conversation.translation import needs_translation
from depositarai.api.retrieval.index import retrieve_from_index
from depositarai.api.retrieval.results import RANKING, TOP_K
from depositarai.api.shared.backend import BackendFailure
from depositarai.api.shared.config import Settings
from depositarai.api.shared.json_schema import matches_schema
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.formats import format_evidence
from depositarai.catalog.query import normalize_query
from depositarai.conditions.predicates import combine
from depositarai.conditions.query import classify_parts
from depositarai.reranker.contract import (
    MODEL_REVISION,
    MODEL_SHA256,
    PROMPT_SHA256,
    rank_scores,
)

KEY = "1" * 64
IDS = [f"00000000-0000-0000-0000-{index:012d}" for index in range(1, 8)]
PLAN = {"kind": "new_search", "topic": "氣候"}
# The model calls of a message that both models refuse.
REFUSAL_CALLS = ["scope"]
SHOWN_RECORDS = "depositarai.api.conversation.catalog_records.shown_records"


_USES = ("include", "also", "only", "exclude", "remove")


class FixtureError(BaseException):
    """The site or a test does something that the real models rule out.

    The site turns every ``Exception`` of a turn into an answer, and a test of
    that answer would pass.
    """


class RoleChoice(NamedTuple):
    phrase: str
    role: str
    supplied: bool


def planner_reply(
    payload, plan, *, choices: list[list[RoleChoice]] | None = None
):
    """Write the planner's reply to one request.

    A test names the roles that matter to it, by the phrase in the message.
    Every other phrase gets the first role that uses it. When requested,
    record the decisions in order, including repeated phrases and retries.

    The schema of a request holds the real planner to it, and so it holds the
    test. To test a service that ignores the schema, put
    ``"outside_schema": True`` into the plan.
    """
    if "error" in plan:
        return plan
    plan = {**plan}
    outside = plan.pop("outside_schema", False)
    words, subject = plan.pop("words", None), plan.pop("list", None)
    schema = payload["reply_schema"]
    if payload.get("which_list"):
        return _checked({"words": words, "list": subject}, schema, outside)
    # Both forms of a reply without conditions have the same other fields.
    fields = schema.get("anyOf", [schema])[0]["properties"]
    conditions = json.loads(payload["message"])["conditions"]
    numbers = {item["phrase"]: key for key, item in conditions.items()}
    named = {
        numbers.get(phrase, phrase): role
        for phrase, role in plan.pop("roles", {}).items()
    }
    roles = dict(named)
    # A model service gets no form for the roles when there are none.
    slots = fields.get("roles", {"properties": {}})["properties"]
    for key, slot in slots.items():
        if key not in named:
            offered = [role for role in slot["enum"] if role != "unsure"]
            roles[key] = next(
                (role for role in (*_USES, *offered) if role in offered),
                "unsure",
            )
    if choices is not None:
        choices.append(
            [
                RoleChoice(item["phrase"], roles[key], key in named)
                for key, item in conditions.items()
            ]
        )
    if "roles" in fields or roles:
        plan["roles"] = roles
    return _checked(with_usual(plan, schema), schema, outside)


def with_usual(reply: dict[str, Any], schema: Any):
    """Add the fields that the test leaves out, with their usual values."""
    # Both forms of a reply without conditions have the same other fields.
    fields = schema.get("anyOf", [schema])[0]["properties"]
    usual: dict[str, Any] = dict.fromkeys(
        {"topic", "record", "back_to"} & fields.keys()
    )
    if limits := fields.get("limits"):
        role = "remove" if reply.get("kind") == "new_search" else "keep"
        usual["limits"] = dict.fromkeys(limits["required"], role)
    return usual | reply


def _checked(reply: dict[str, Any], schema: Any, outside: bool):
    text = json.dumps(reply, ensure_ascii=False)
    if matches_schema(reply, schema) == outside:
        problem = "keeps to" if outside else "breaks"
        raise FixtureError(f"this reply {problem} the schema: {text}")
    return {"reply": text}


def ranked_with_digests(scores, prompt_sha256=PROMPT_SHA256):
    """Build the ranking worker's reply after reading model headers."""
    return {
        **rank_scores(scores),
        "_reranker_digests": [MODEL_SHA256, prompt_sha256],
    }


def result(index: int, score: float) -> dict:
    return {
        "dataset_id": f"00000000-0000-0000-0000-{index:012d}",
        "name": f"dataset-{index}",
        "title": f"第 {index} 個氣候資料集",
        "url": f"https://data.depositar.io/dataset/dataset-{index}",
        "notes": f"這是第 {index} 個候選資料的連續證據,包含 ERA5 與 WRF。",
        "organization_id": f"org-{index}",
        "organization_name": f"organization-{index}",
        "organization_title": f"研究機構 {index}",
        "tags": ["氣候", "臺灣"],
        "groups": ["研究資料"],
        "resource_formats": ["CSV", "PDF"],
        "resource_context": [],
        "license_id": "cc-by",
        "license_title": "Creative Commons Attribution",
        "licence": {"id": "cc-by"},
        "metadata_created": "2026-01-01T00:00:00",
        "metadata_modified": "2026-09-10T00:00:00",
        "temporal_coverage": {
            "start": "2020",
            "end": "2025",
            "status": "complete",
        },
        "resource_count": 2,
        "rank_fusion_score": score,
        "searchers": ["opensearch-bm25", "opensearch-knn"],
    }


def csv_context(
    dataset_url: str, identifier: str, name: str, columns: list[str]
):
    return {
        "resource_id": identifier,
        "name": name,
        "format": "CSV",
        "url": dataset_url + "/resource/" + identifier,
        "columns": columns,
        "excerpt": "",
    }


def _digest(query: str):
    return hashlib.sha256(normalize_query(query).encode("utf-8")).hexdigest()


def report(query: str | None, count: int = TOP_K, *, conditions=None) -> dict:
    """Write the answer of the index. Without a query, it fits every one."""
    rows = [result(index, 1.0 / index) for index in range(1, count + 1)]
    return {
        "manifest_sha256": "b" * 64,
        "query_sha256": None if query is None else _digest(query),
        "conditions": copy.deepcopy(conditions)
        if conditions is not None
        else {},
        "ranking": RANKING,
        "results": rows,
    }


def without_first_dataset(payload: Mapping[str, Any], settings: Settings):
    """A saved search runs again after the first result has disappeared."""
    found = report(payload["query"], count=2, conditions=payload["conditions"])
    found["manifest_sha256"] = settings.manifest_sha256
    found["results"].pop(0)
    return found


def facet_bundle(metadata: Mapping[str, Mapping[str, Any]]):
    documents = tuple(
        {"dataset_id": key, "organization_id": row["publisher"][0]}
        for key, row in metadata.items()
        if row.get("publisher")
    )
    return CatalogBundle("a" * 64, "b" * 64, documents, {}, metadata)


async def in_memory(function, *args, **kwargs):
    """Run fixture reads inline, without an executor or a socket."""
    return function(*args, **kwargs)


def browse_bundle():
    documents, metadata = [], {}
    rows = (
        (1, "2023-10-01T00:00:00Z", "PDF", "67000310"),
        (2, "2025-01-01T00:00:00Z", "PDF", "63000010"),
        (3, "2026-01-01T00:00:00Z", "CSV", "67000310"),
        (4, "2026-01-02T00:00:00Z", "PDF", "67000310"),
        (5, "", "PDF", "67000310"),
    )
    for index, updated, fmt, place in rows:
        row = result(index, 1.0)
        row.update(metadata_modified=updated, resource_formats=[fmt])
        documents.append(row)
        meta = condition_document("2020", "2020", formats=[fmt])
        meta["title"] = row["title"]
        meta["extent"] = {"provenance": "inferred_region", "codes": [place]}
        metadata[row["dataset_id"]] = meta
    return CatalogBundle("a" * 64, "b" * 64, tuple(documents), {}, metadata)


def searched_as_text(*words):
    """Return the notice about words that no condition holds."""
    named = "、".join(f"「{word}」" for word in words)
    return (
        f"{named}只用於文字搜尋，沒有用來篩選。"
        "如需篩選，請使用結果上方的篩選條件。"
    )


def formats(include=(), mode="any", exclude=()):
    """One dataset-level format or extension group (conditions-v1 shape)."""
    return {"mode": mode, "include": list(include), "exclude": list(exclude)}


def condition_document(
    start=None,
    end=None,
    formats=None,
    file_years=(),
    title=None,
):
    """Each listed value is one resource's declared format ("" = none);
    *file_years* are the years resource names show; *title* is the
    (start, end) period the title names."""
    declared = list(formats or [])
    return {
        "temporal": {"start": start, "end": end},
        "file_years": list(file_years),
        "title_coverage": None
        if title is None
        else dict(zip(("start", "end"), title)),
        "resource_formats": sorted({f for f in declared if f}),
        "resource_declared_formats": declared,
    }


def record_metadata(title: str):
    """The empty description fields of a shown catalog record."""
    return {
        **condition_document(),
        "title": title,
        "resource_evidence": [],
        "spatial_issues": [],
        "keywords": [],
        "language": [],
        "data_type": [],
    }


def upload(name):
    """A platform upload URL whose stored file name is *name*."""
    return (
        "https://data.depositar.io/dataset/fixture/resource/"
        "00000000-0000-4000-8000-000000000009/download/" + name
    )


def resource(url="", declared="", content=None):
    """One resource's format evidence from the catalog producer."""
    return format_evidence({"format": declared, "url": url}, content)


def evidence_document(*resources, start=None, end=None):
    """Condition metadata as a sealed bundle derives it, one entry per
    resource."""
    document = condition_document(start, end)
    del document["resource_declared_formats"]
    document["resource_formats"] = sorted(
        {r["declared"] for r in resources if r["declared"]}
    )
    document["resource_evidence"] = list(resources)
    return document


CONDITIONS = {"time": {"start": "2025-01-01", "end": "2025-12-31"}}


def classify(meta, conditions, **known):
    """The state of a projected row for all conditions together."""
    return combine(classify_parts(meta, conditions, **known).values())


def condition_parts(states, conditions):
    """Per-condition labels whose three-valued AND equals each state."""
    fields = sorted(conditions)
    return {
        key: {
            field: state if index == 0 else "match"
            for index, field in enumerate(fields)
        }
        for key, state in states.items()
    }


class RetrievalFixture:
    def __init__(self):
        self.calls = []
        self.retrieval = None
        self.rerank = {
            "order": [4, 3, 2, 1, 0],
            "model_revision": MODEL_REVISION,
        }
        self.states = {
            IDS[0]: "unknown",
            IDS[1]: "match",
            IDS[2]: "match",
            IDS[3]: "match",
            IDS[4]: "match",
        }
        self.state_digest = "b" * 64
        self.state_error = None
        self.parts = None

    async def call(self, operation, payload, timeout):
        self.calls.append((operation, payload, timeout))
        if operation == "retrieve":
            value = (
                self.retrieval
                if self.retrieval is not None
                else report(payload["query"], conditions=payload["conditions"])
            )
        else:
            value = {
                "rerank": self.rerank,
                "condition_states": self.state_error
                or {
                    "states": self.states,
                    "parts": self.parts
                    if self.parts is not None
                    else condition_parts(
                        self.states, payload.get("conditions", {})
                    ),
                    "manifest_sha256": self.state_digest,
                },
                "ready": {"ready": True, "documents": 5},
            }[operation]
        if isinstance(value, Exception):
            raise value
        return copy.deepcopy(value)


class ConversationFixture:
    def __init__(self):
        self.retrieval_settings = Settings(
            "a" * 40, "b" * 64, Path("/catalog"), Path("/unused")
        )
        # The worker dispatches "retrieve" to retrieve_from_index. Keep its
        # signature even when a test supplies a different catalog.
        self.retrieve = create_autospec(
            retrieve_from_index, side_effect=self._retrieve
        )
        self.calls = []
        # The reply to every request, or a function that reads the request.
        self.plan = copy.deepcopy(PLAN)
        self.planner_choices: list[list[RoleChoice]] = []
        # Or out_of_scope, or unsafe. Then the reply is "rejected".
        self.scope = {"decision": "search"}
        self.agent_choice = {"agent": "search"}
        self.subject = {"asks_for": "data"}
        # Agrees with every refusal of the scope model. Every typed message
        # asks for it at the same time as the scope, so it is listed apart.
        self.opinion = {"asks_for": "nothing"}
        self.opinion_calls = []
        self.site_section = {"about": "basics"}
        self.fail = None
        self.retrieval = None
        self.translation = {"topic_zh": None}
        self.catalog_answer = {
            "dataset": [],
            "status": "insufficient",
            "citations": [],
            "order": "as_selected",
        }
        # A choice, or a function that picks from the offered passages.
        self.file_quotes = {"status": "not_found", "passages": []}
        # The reply for a Chinese topic, which asks for English forms.
        self.english = {"topic_en": []}
        self.overview = {
            "status": "ok",
            "sentences": [
                {"text": "氣候觀測資料涵蓋 2020 年。", "sources": [1]}
            ],
            "timing_ms": {},
            "model_ms": 1.0,
        }

    # Model operations answer a copy of the attribute a test sets.
    MODEL_REPLIES: ClassVar[dict[str, str]] = {
        "scope": "scope",
        "conversation_choose_agent": "agent_choice",
        "conversation_second_opinion": "opinion",
        "conversation_site_section": "site_section",
        "conversation_translate": "translation",
        "conversation_overview": "overview",
        "conversation_catalog_answer": "catalog_answer",
        "conversation_file_quotes": "file_quotes",
    }

    def role_trace(self):
        """Show who chose each role, keeping retries separate."""
        attempts = []
        for choices in self.planner_choices:
            roles = [
                f"{c.phrase!r}={c.role} ({'test' if c.supplied else 'fake'})"
                for c in choices
            ]
            attempts.append(", ".join(roles) or "no phrases")
        return "Planner roles: " + (" -> ".join(attempts) or "no reply")

    def record(self, operation, *details):
        early = operation == "conversation_second_opinion"
        calls = self.opinion_calls if early else self.calls
        calls.append((operation, *copy.deepcopy(details)))

    async def call(self, operation, payload, timeout):
        self.record(operation, payload, timeout)
        if operation == self.fail:
            raise BackendFailure("private error must not escape")
        if operation == "conversation_translate" and not needs_translation(
            payload["topic"]
        ):
            return copy.deepcopy(self.english)
        if operation == "conversation_plan":
            return self._plan(payload)
        if operation in self.MODEL_REPLIES:
            return self.model_reply(operation, payload)
        if operation == "ready":
            return {"ready": True, "documents": 5, "reranker_ready": True}
        if operation == "retrieve":
            return self.retrieve(payload, self.retrieval_settings)
        if operation == "condition_states":
            states = {
                k: "unknown" if i == 0 else "match"
                for i, k in enumerate(payload["ids"])
            }
            return {
                "manifest_sha256": "b" * 64,
                "states": states,
                "parts": condition_parts(states, payload["conditions"]),
            }
        if operation == "rerank":
            return {
                "model_revision": MODEL_REVISION,
                "order": list(range(len(payload["passages"]))),
            }
        raise AssertionError(operation)

    def _plan(self, payload):
        # A turn starts with the scope, so both requests are of one turn.
        twice = [("conversation_plan", payload)] * 2
        if [call[:2] for call in self.calls[-2:]] == twice:
            raise FixtureError("the second try repeats the first request")
        if isinstance(self.plan, Exception):
            raise self.plan
        plan = self.plan(payload) if callable(self.plan) else self.plan
        return planner_reply(payload, plan, choices=self.planner_choices)

    def model_reply(self, operation, payload):
        name = self.MODEL_REPLIES[operation]
        if name == "scope" and "message" in payload:
            name = "subject"
        reply = getattr(self, name)
        return copy.deepcopy(reply(payload) if callable(reply) else reply)

    def _retrieve(self, payload: Mapping[str, Any], settings: Settings):
        if isinstance(self.retrieval, Exception):
            raise self.retrieval
        if self.retrieval is not None:
            found = copy.deepcopy(self.retrieval)
            if found.get("query_sha256", "") is None:
                found["query_sha256"] = _digest(payload["query"])
            return found
        found = report(payload["query"], conditions=payload["conditions"])
        found["manifest_sha256"] = settings.manifest_sha256
        return found


class ConversationHTTPFixture:
    """A plain HTTP fixture whose owning test controls client/file cleanup."""

    def __init__(
        self, parent, backend=None, *, query="找氣候資料", **settings
    ):
        import tempfile

        from depositarai.api.conversation.app import create_app
        from tests.support.asgi_client import ASGITestClient
        from tests.support.private_files import private_text

        temporary = tempfile.TemporaryDirectory()
        parent.addCleanup(temporary.cleanup)
        self.key_file = private_text(Path(temporary.name) / "key", KEY + "\n")
        self.settings = Settings(
            "a" * 40,
            "b" * 64,
            Path("/catalog"),
            self.key_file,
            **{"rerank_enabled": True, **settings},
        )
        self.backend = backend or ConversationFixture()
        self.query = query
        self.client = ASGITestClient(
            create_app(self.settings, self.backend), raise_app_exceptions=False
        )
        parent.addCleanup(self.client.close)
        self.headers = {"Authorization": "Bearer " + KEY}

    def ready(self):
        return self.client.get("/readyz", headers=self.headers)

    def turn(self, **body):
        from depositarai.api.conversation.wire.older_websites import (
            TURN_CONTRACT_HEADER,
        )
        from depositarai.transport.version import CONVERSATION_CONTRACT_VERSION

        # A caller without this header gets the replies of an older website.
        contract = {TURN_CONTRACT_HEADER: str(CONVERSATION_CONTRACT_VERSION)}
        return self.client.post(
            "/v1/turn",
            headers={**self.headers, **contract},
            json={"query": self.query, **body},
        )

    def overview(self, **body):
        return self.client.post(
            "/v1/overview",
            headers=self.headers,
            json={
                "query": "找氣候資料",
                "catalog_manifest_sha256": "b" * 64,
                "dataset_ids": [IDS[0], IDS[1]],
                **body,
            },
        )


class ClosingResponse:
    """Model Python 3.13 clearing HTTPResponse.fp after a complete read1."""

    def __init__(
        self, body: bytes, url: str, *, declared_length: int | None = None
    ) -> None:
        self.code = 200
        self.headers = {
            "Content-Type": "application/json",
            "Content-Length": str(
                len(body) if declared_length is None else declared_length
            ),
        }
        self._body = body
        self._url = url
        self._closed = False
        self.fp = SimpleNamespace(
            raw=SimpleNamespace(
                _sock=SimpleNamespace(settimeout=lambda _value: None)
            )
        )

    def isclosed(self):
        return self._closed

    def read1(self, _size):
        body, self._body = self._body, b""
        if body:
            self._closed = True
            self.fp = None
        return body

    def geturl(self):
        return self._url

    def close(self):
        self._closed = True


class StaticOpener:
    def __init__(self, response) -> None:
        self.response = response

    def open(self, _request, timeout):
        self.timeout = timeout
        return self.response


class SequenceOpener:
    def __init__(self, *responses) -> None:
        self.responses = list(responses)

    def open(self, _request, timeout):
        self.timeout = timeout
        return self.responses.pop(0)
