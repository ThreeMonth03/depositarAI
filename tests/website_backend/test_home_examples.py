"""Trace the questions printed on the home page through an ordinary turn."""

import asyncio
import json
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval import index
from depositarai.api.shared.config import Settings
from depositarai.conditions.predicates import combine
from depositarai.operations.shared.paths import repository_root
from tests.support.dataset_fixtures import (
    ConversationFixture,
    browse_bundle,
    in_memory,
    report,
)
from tests.support.private_files import private_text

ROOT = repository_root()


def examples(locale: str):
    source = (ROOT / f"web/src/locale-{locale}.ts").read_text(encoding="utf-8")
    block = re.search(r"searchExamples: \[(.*?)^\s*\],", source, re.M | re.S)
    assert block is not None
    return [
        json.loads(literal)
        for literal in re.findall(r'"(?:[^"\\]|\\.)*"', block[1])
    ]


@pytest.mark.parametrize("locale", ["en", "zh-tw"])
def test_home_examples_state_literal_conditions(locale: str):
    queries = examples(locale)
    expected = [
        {},
        {
            "place": ("county:63000",),
            "time": ("2024", "2024"),
            "formats": ("CSV",),
        },
        {},
    ]
    assert len(queries) == len(expected)
    for query, values in zip(queries, expected, strict=True):
        found = {item.field: item.values for item in read_mentions(query)}
        assert found == values, query


@pytest.fixture(scope="module")
def catalog():
    bundle = browse_bundle()
    titles = (
        "颱風路徑",
        "Taipei River water quality",
        "河川水質",
        "Lake water quality",
        "Rainfall",
    )
    for row, title in zip(bundle.documents, titles, strict=True):
        row.update(title=title, notes="", tags=[], groups=[])
    # The second row is in Taipei. The third has CSV but is in Tainan.
    river = bundle.documents[1]
    river["resource_formats"] = ["CSV"]
    meta = bundle.condition_metadata[river["dataset_id"]]
    meta.update(
        resource_formats=["CSV"],
        resource_declared_formats=["CSV"],
        temporal={"start": "2024", "end": "2024"},
    )
    return bundle


class ExampleBackend(ConversationFixture):
    """Stand in for the index with literal matches on the submitted forms."""

    def __init__(self, bundle: SimpleNamespace):
        super().__init__()
        self.bundle = bundle
        self.retrieve.side_effect = self.recall

    def parts(self, key: str, conditions: dict):
        metadata = self.bundle.condition_metadata
        place = conditions.get("place")
        area = index.code_area_members(metadata, place) if place else None
        return index.condition_parts(key, metadata[key], conditions, area)

    def recall(self, payload: dict, settings: Settings):
        assert payload.keys() == {
            "query",
            "top_k",
            "conditions",
            "withdrawn",
            "alternates",
        }
        assert type(payload["top_k"]) is int
        assert 1 <= payload["top_k"] <= index.MAX_RETRIEVED
        query = payload["query"]
        forms = [
            query,
            *index.checked_alternates(payload["alternates"], query),
        ]
        withdrawn = index.withdrawn_ids(payload["withdrawn"])
        conditions = payload["conditions"]
        found = report(query, count=0, conditions=conditions)
        assert settings.manifest_sha256 == self.bundle.manifest_sha256
        for row in self.bundle.documents:
            if row["dataset_id"] in withdrawn:
                continue
            if not any(
                form.casefold() in row["title"].casefold() for form in forms
            ):
                continue
            parts = self.parts(row["dataset_id"], conditions)
            if combine(parts.values()) != "outside":
                found["results"].append(row)
                if len(found["results"]) == payload["top_k"]:
                    break
        return found

    async def call(self, operation: str, payload: dict, timeout: float):
        if operation != "condition_states":
            return await super().call(operation, payload, timeout)
        parts = {
            key: self.parts(key, payload["conditions"])
            for key in payload["ids"]
        }
        return {
            "manifest_sha256": self.bundle.manifest_sha256,
            "parts": parts,
            "states": {
                key: combine(fields.values()) for key, fields in parts.items()
            },
        }


@pytest.fixture
def ask(catalog: SimpleNamespace):
    # ConversationFixture stands in for scope, planning and translation.
    # The index does literal recall. The engine checks the replies, applies
    # conditions and counts the catalog with the production code.
    backend = ExampleBackend(catalog)
    settings = Settings(
        "a" * 40, catalog.manifest_sha256, Path("catalog"), Path("key")
    )
    engine = ConversationEngine(settings, backend)
    engine.search.facets.bundle = catalog

    def turn(query: str, plan: dict, *, zh: str, en: str):
        backend.plan = plan
        backend.translation = {"topic_zh": zh}
        backend.english = {"topic_en": [en]}
        reply = asyncio.run(engine.turn(TurnRequest(query=query), "test"))
        assert reply.status == "ok", query
        return reply

    with (
        patch("asyncio.to_thread", in_memory),
        patch(
            "depositarai.api.conversation.execute.periods.sealed_bundle",
            return_value=catalog,
        ),
    ):
        yield turn


@pytest.mark.parametrize("locale", ["en", "zh-tw"])
def test_example_searches_find_the_expected_datasets(
    ask: Callable[..., TurnResponse], catalog: SimpleNamespace, locale: str
):
    typhoon, river, _ = examples(locale)
    english = locale == "en"
    tracks = ask(
        typhoon,
        {"kind": "new_search", "topic": typhoon},
        zh="颱風路徑",
        en="Typhoon tracks",
    )
    assert tracks.search is not None
    assert tracks.search.cards, typhoon
    expected = catalog.documents[0]["dataset_id"]
    assert tracks.search.cards[0].dataset_id == expected

    water = ask(
        river,
        {
            "kind": "new_search",
            "topic": "River water quality" if english else "河川水質",
            "roles": {
                "Taipei City" if english else "臺北市": "include",
                "2024" if english else "2024 年": "include",
                "CSV": "only",
            },
        },
        zh="河川水質",
        en="River water quality",
    )
    assert water.search is not None
    assert water.search.cards, river
    first = water.search.cards[0]
    assert first.dataset_id == catalog.documents[1]["dataset_id"]
    assert first.condition_status == "match"
    assert water.state.place == "prefer:63000"
    applied = water.search.applied_conditions
    assert applied is not None
    assert applied.time is not None
    assert applied.time.start == "2024-01-01"
    assert applied.time.end == "2024-12-31"
    assert applied.formats is not None
    assert applied.formats.include == ["CSV"]


@pytest.mark.parametrize(
    ("locale", "topic", "answer"),
    [
        (
            "en",
            "water quality",
            "3 datasets match: title and description together contain both "
            "“water” and “quality” or, in Chinese, “水質”.",
        ),
        (
            "zh-tw",
            "水質",
            "有 3 筆資料集符合：標題和描述合起來包含「水質」，"
            "或英文「water」和「quality」。",
        ),
    ],
)
def test_example_count_names_the_words_it_counted(
    ask: Callable[..., TurnResponse],
    locale: str,
    topic: str,
    answer: str,
    tmp_path: Path,
):
    _, _, question = examples(locale)
    reply = ask(
        question,
        {"kind": "count", "topic": topic},
        zh="水質",
        en="water quality",
    )
    assert reply.reason == "catalog_count"
    assert reply.search is not None
    assert len(reply.search.cards) == 3
    assert reply.followup_notice == answer
    assert reply.plan is not None and reply.plan.action == "new_search"
    assert reply.state.topic == topic
    assert reply.retrieval_text is not None
    if locale == "zh-tw":
        assert reply.retrieval_text.query_en == ["water quality"]
    else:
        assert reply.retrieval_text.query_zh == "水質"
    from depositarai.website_backend.public_reply import browser_turn
    from depositarai.website_backend.sessions import Session
    from depositarai.website_backend.turn import _project_result, _settle

    session = Session(expires=1)
    received = TurnResponse.model_validate_json(reply.model_dump_json())
    _settle(session, received, TurnRequest(query=question))
    page = _project_result(session, received)
    assert page["followup_notice"] == answer
    assert len(page["search"]["cards"]) == 3
    assert "count_selection" not in page
    assert "count_version" not in page
    assert session.message is None
    assert session.saved_search(1).count_selection == reply.count_selection
    assert session.previous_turn()["previous_count"] == reply.count_selection
    assert session.previous_search({"op": "repeat"})["count_selection"] == (
        reply.count_selection
    )
    key = private_text(tmp_path / "key", "a" * 64)
    public = browser_turn(
        {
            "version": 1,
            "result": page,
            "context_used": {
                "reference_date": "2026-01-01",
                "timezone": "UTC",
            },
        },
        key,
        current=True,
    )
    assert public["result"]["followup_notice"] == {"text": answer}
    assert len(public["result"]["search"]["cards"]) == 3


def test_a_count_page_needs_its_answer_and_the_same_selection(ask):
    reply = ask(
        "How many water datasets?",
        {"kind": "count", "topic": "water"},
        zh="水",
        en="water",
    )
    data = reply.model_dump()
    assert data["search"]["ranking"] == "catalog-selection"
    selection = reply.count_selection
    assert selection is not None
    other = selection.model_copy(update={"scope": SearchState(topic="rain")})
    for change in (
        {"status": "unavailable"},
        {"followup_notice": None},
        {"count_selection": None},
        {"count_selection": other.model_dump()},
        {"reason": "none", "followup_notice": None},
    ):
        with pytest.raises(ValidationError, match="count page"):
            TurnResponse.model_validate(data | change)
    ranked = {
        **data["search"],
        "ranking": "opensearch-haystack-rrf",
        "rerank_status": "disabled",
    }
    with pytest.raises(ValidationError, match="count page"):
        TurnResponse.model_validate(data | {"search": ranked})
    with pytest.raises(ValidationError, match="do not commit"):
        TurnResponse.model_validate(
            data | {"search": None, "followup_notice": None}
        )
