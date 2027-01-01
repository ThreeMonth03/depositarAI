"""Preserve catalog fields and use preloaded catalog facets in a turn."""

import asyncio
import json
import time
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from depositarai.api.conversation import catalog_records, file_quotes
from depositarai.api.conversation.context import TurnContext
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.execute import (
    answer,
    browse,
    search,
    version_file,
)
from depositarai.api.conversation.message import ReadMessage
from depositarai.api.conversation.turn.apply import apply_roles
from depositarai.api.conversation.turn.roles import allowed_roles
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import (
    CountSelection,
    SearchState,
    ShownRecord,
    TurnRequest,
)
from depositarai.api.retrieval.engine import RetrievalEngine
from depositarai.api.retrieval.facets import FacetLabels
from depositarai.api.shared import catalog
from depositarai.api.shared.config import Settings
from depositarai.api.shared.stages import STAGE_TRACE_HEADER, capture_stages
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.choices import CATALOG_FIELDS
from depositarai.catalog.coverage import dated_versions
from depositarai.eligibility import EligibilityError
from tests.api.conversation.fixtures.quotes import entry
from tests.support.conversation_http import CLOCK, ConversationHTTPCase
from tests.support.dataset_fixtures import (
    IDS,
    KEY,
    PLAN,
    REFUSAL_CALLS,
    ConversationFixture,
    browse_bundle,
    facet_bundle,
    in_memory,
)
from tests.support.dataset_fixtures import formats as format_state


def _file_turn(question):
    backend = ConversationFixture()
    settings = backend.retrieval_settings
    now = time.monotonic()
    return TurnContext(
        settings,
        backend,
        RetrievalEngine(backend, settings),
        TurnRequest(query=question),
        "test",
        arrived=now,
        started=now,
    )


def test_a_passage_and_an_absence_cannot_both_be_the_answer(monkeypatch):
    question = "How was the water sampled?"
    turn = _file_turn(question)
    record = ShownRecord(rank=1, dataset_id=IDS[0], title="Ponds")
    item = entry("ponds", 1, "water.pdf", "PDF", "Samples taken at dawn.")
    files = {IDS[0]: [(item["context"], item["index_text"])]}
    monkeypatch.setattr(file_quotes, "file_texts", lambda *_: files)
    for passages in ([1], []):
        turn.backend.file_quotes = {
            "status": "not_found",
            "passages": passages,
        }
        reply = asyncio.run(
            file_quotes.answer(turn, [record], question, about_files=True)
        )
        assert (reply is None) == bool(passages)
    turn.backend.file_quotes = {"status": "found", "passages": []}
    answer = file_quotes.answer(turn, [record], question, about_files=True)
    assert asyncio.run(answer) is None


def test_quotes_and_file_counts_keep_card_order(monkeypatch):
    question = "How was the water sampled?"
    turn = _file_turn(question)
    records = [
        ShownRecord(rank=i, dataset_id=key, title=name, file_count=i)
        for i, (key, name) in enumerate(zip(IDS, ("Ponds", "Rivers")), 1)
    ]
    files = {}
    for row in records:
        file = entry(row.title, row.rank, "water.pdf", "PDF", row.title)
        files[row.dataset_id] = [(file["context"], row.title)]
    monkeypatch.setattr(file_quotes, "file_texts", lambda *_: files)
    turn.backend.file_quotes = {"status": "found", "passages": [2, 1, 1]}
    reply = asyncio.run(
        file_quotes.answer(turn, records, question, about_files=True)
    )
    assert [q.text for q in reply.quotes] == ["Ponds", "Rivers"]
    turn.backend.file_quotes = {"status": "not_found", "passages": []}
    reply = asyncio.run(
        file_quotes.answer(turn, records, question, about_files=True)
    )
    assert reply.message.index("Ponds") < reply.message.index("Rivers")


@pytest.mark.parametrize("question", ["Hills", "survey", "columns"])
def test_a_table_is_found_by_its_title_name_or_kind(monkeypatch, question):
    records = [
        ShownRecord(rank=1, dataset_id=IDS[0], title="Ponds"),
        ShownRecord(rank=2, dataset_id=IDS[1], title="Hills"),
    ]
    texts = entry("ponds", 1, "notes", "PDF", "Rainfall")
    names = ["測站", "電話 0912-345-678"]
    table = entry("hills", 2, "survey", "CSV", names)
    files = {
        row.dataset_id: [(file["context"], file["index_text"])]
        for row, file in zip(records, (texts, table), strict=True)
    }
    monkeypatch.setattr(file_quotes, "file_texts", lambda *_: files)
    found = file_quotes._read(_file_turn(question).settings, records)
    passage = file_quotes._rank(found, question, set(), ())[0].quote
    assert passage.text.startswith("測站")
    # The page and the model get no phone number from a header.
    assert "0912" not in passage.text


def test_only_passages_in_the_other_language_use_the_translation(monkeypatch):
    turn = _file_turn("How deep?")
    turn.backend.translation = {"topic_zh": "水深"}
    record = ShownRecord(rank=1, dataset_id=IDS[0], title="Ponds")
    file = entry("ponds", 1, "notes.pdf", "PDF", "")
    texts = ["Survey", *["Notes"] * 78, "Depth at station 水深", "水深"]
    files = {IDS[0]: [(file["context"], text) for text in texts]}
    monkeypatch.setattr(file_quotes, "file_texts", lambda *_: files)
    monkeypatch.setattr(
        file_quotes, "time", SimpleNamespace(monotonic=lambda: 0)
    )
    passages = asyncio.run(
        file_quotes.best_passages(turn, [record], "How deep?", 19)
    )
    expected = ["Survey", *["Notes"] * 10, "水深"]
    assert [p.quote.text for p in passages] == expected


def test_file_questions_use_only_needed_models(monkeypatch):
    turn = _file_turn("水深")
    turn.settings = replace(turn.settings, rerank_enabled=True)
    record = ShownRecord(rank=1, dataset_id=IDS[0], title="Ponds")
    file = entry("ponds", 1, "notes.pdf", "PDF", "")
    for question, word, count in (
        ("水深", "2024", 81),
        ("水深" * 1000, "Depth", 81),
        ("水深", "水深", 12),
    ):
        files = {IDS[0]: [(file["context"], word)] * count}
        monkeypatch.setattr(file_quotes, "file_texts", lambda *_: files)
        turn.backend.calls.clear()
        passages = asyncio.run(
            file_quotes.best_passages(turn, [record], question, turn.deadline)
        )
        assert len(passages) == 12
        assert {op for op, *_ in turn.backend.calls} == (
            {"rerank"} if count > 12 else set()
        )


def test_two_organizations_with_one_title_cannot_set_a_filter(tmp_path):
    title = "青山研究所"
    records = {
        "one": {"publisher": (title,)},
        "two": {"publisher": (title,)},
    }
    documents = tuple(
        {"dataset_id": key, "organization_id": key} for key in records
    )
    bundle = CatalogBundle("a", "b", documents, {}, records)
    settings = Settings("a" * 40, "b" * 64, tmp_path, tmp_path / "key")
    retrieval = RetrievalEngine(None, settings)
    retrieval.facets.bundle = bundle
    request = TurnRequest(query="找青山研究所發布的資料")
    turn = TurnContext(
        settings, None, retrieval, request, "test", arrived=0, started=0
    )
    _, read = asyncio.run(ReadMessage().run(turn, request))
    (item,) = read.condition_mentions
    assert item.field == "other"
    assert not item.values


def test_publisher_from_facets_changes_only_the_publisher(tmp_path):
    settings = Settings("a" * 40, "b" * 64, tmp_path, tmp_path / "key")
    retrieval = RetrievalEngine(None, settings)
    retrieval.facets.bundle = facet_bundle(
        {
            "one": {"publisher": ("Bay Lab",)},
            "two": {"publisher": ("Bay Lab East",)},
        }
    )
    state = SearchState(
        topic="tides",
        publisher=format_state(["Bay Lab"]),
        formats=format_state(["CSV"]),
    )
    request = TurnRequest(query="published by Bay Lab East", state=state)
    turn = TurnContext(
        settings, None, retrieval, request, "test", arrived=0, started=0
    )
    _, read = asyncio.run(ReadMessage().run(turn, request))
    assert read.edits_only
    (item,) = read.condition_mentions
    assert "only" in allowed_roles(item, state)
    applied = apply_roles(
        state, read.condition_mentions, {"1": "only"}, None, "refine"
    )
    assert applied.state == state.updated(
        {"publisher": format_state(["Bay Lab East"])}
    )
    assert applied.placed == {"1": "state"}
    assert not applied.notices


@pytest.mark.parametrize(
    ("query", "role", "field"),
    [
        ("tides published by Bay Lab", "include", "include"),
        ("tides not published by Bay Lab", "exclude", "exclude"),
        ("tides published by Unknown", "include", None),
    ],
)
def test_publisher_decision_reaches_retrieval(query, role, field, monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    backend = ConversationFixture()
    engine = ConversationEngine(backend.retrieval_settings, backend)
    engine.search.facets.bundle = facet_bundle(
        {"one": {"publisher": ("Bay Lab",)}}
    )
    backend.plan = {
        "kind": "new_search",
        "topic": "tides",
        "roles": {"1": role},
    }
    reply = asyncio.run(engine.turn(TurnRequest(query=query), "test"))
    assert reply.status == "ok"
    payload = next(p for op, p, _ in backend.calls if op == "retrieve")
    if field:
        assert getattr(reply.state.publisher, field) == ["Bay Lab"]
        assert payload["conditions"]["publisher"][field] == ["Bay Lab"]
    else:
        assert reply.state.publisher is None
        assert "publisher" not in payload["conditions"]
        assert any(
            "published by Unknown" in notice for notice in reply.notices
        )


def test_count_survives_when_the_combined_filters_cannot_be_saved(monkeypatch):
    from .fixtures.catalog_counts import BROWSE

    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    backend = ConversationFixture()
    engine = ConversationEngine(backend.retrieval_settings, backend)
    bundle = browse_bundle()
    names = [f"{index}{'水' * 142}" for index in range(8)]
    state = SearchState(
        topic="rain",
        publisher={"include": names[:4], "exclude": names[4:]},
    )
    for index, doc in enumerate(bundle.documents):
        doc.update(title="rain", notes="")
        row = bundle.condition_metadata[doc["dataset_id"]]
        row.update(publisher=[names[index]], language=["eng"])
    engine.search.facets.bundle = bundle
    backend.plan = {"kind": "count", "roles": {"1": "include"}}
    request = TurnRequest(
        query="其中有幾筆是英文資料？", state=state, locale="en"
    )
    with patch(f"{BROWSE}.sealed_bundle", return_value=bundle):
        reply = asyncio.run(engine.turn(request, "count"))
    assert reply.status == "ok"
    assert "4 datasets match" in reply.message
    assert reply.state == state
    assert reply.count_selection is None


class ConversationHTTPTests(ConversationHTTPCase):
    CATALOG_PHRASINGS = (
        "只要海岸研究中心的，排除影像，只要英文或中文資料",
        "潮位觀測，語言中文或英文",
        "潮位觀測，類型影像/文件",
        "潮位觀測附 images 和文件供參考",
        "潮位觀測，語言中文、English",
        "潮位由北岸台、Bay Lab 和潮汐站聯合編製",
        "潮位由北岸台/Bay Lab 聯合編製",
        "北岸台海洋組、Bay Lab 發布的潮位 open data",
        "潮位觀測中文或英文優先",
        "潮位觀測影像/文件皆可參考",
        "不要包含影像/文件",
        "不包含北岸台發布的",
        "別包含中文或 English",
        "非英文資料",
        "去掉 Bay Lab 和潮汐站",
        "not include 中文、英文",
        "without including images",
        "except for documents",
        "別包含 images。只要中文。",
        "去掉 images 和中文資料",
        "不包含中文，另外只要中文",
        "僅限北岸台以外",
        "Bay Lab 以外的",
        "發布者北岸台海洋組除外",
        "資料類型影像之外",
        "type: documents 不算",
        "語言中文不要",
        "僅限 English except",
        "in Japanese excluded",
        "僅限影像、文件以外",
        "找北岸台的歷史沿革",
        "Bay Lab 潮流模式研究",
        "只要影像辨識研究資料",
        "找文件分析方法的資料",
        "只要英文能力測驗資料",
        "《日文潮位圖》相關觀測",
        "語言是社會學的研究主題，找語言不平等的資料",
        "資料類型分類法的研究資料",
        "找日文研究，發布者北岸台",
        "find 影像辨識 data by Bay Lab",
        "北岸台的沿革，類型 文件",
        "中文辨識研究，type: images",
        "Bay Lab 潮流研究的英文版",
        "find 文件管理 data in English",
    )

    def catalog_text_snapshot(self, query: str, **body: Any):
        self.backend.calls.clear()
        response = self.client.post(
            "/v1/turn",
            headers={
                "Authorization": "Bearer " + KEY,
                STAGE_TRACE_HEADER: "1",
            },
            json={"query": query, "context": CLOCK, **body},
        )
        self.assertEqual(200, response.status_code, response.text)
        value = response.json()
        snapshot = {
            key: value[key]
            for key in ("status", "reason", "plan", "state", "notices")
        }
        snapshot["operations"] = [
            [op, payload]
            for op, payload, _ in self.backend.calls
            if op in ("conversation_plan", "retrieve", "retrieve_lexical")
        ]
        return snapshot

    def test_conforming_refinement_keeps_existing_catalog_conditions(self):
        state = SearchState(
            topic="河口觀測",
            publisher=format_state(["北岸台"]),
            data_type=format_state(exclude=["文件"]),
            language=format_state(["zho"]),
            licence=format_state(["open"]),
            file_access=format_state(["available"]),
        ).model_dump()
        self.backend.plan = {"kind": "replace", "topic": "河口鳥類"}
        result = self.catalog_text_snapshot("河口鳥類", state=state)
        self.assertEqual("ok", result["status"])
        self.assertEqual({**state, "topic": "河口鳥類"}, result["state"])
        self.assertTrue(set(CATALOG_FIELDS).isdisjoint(result["plan"]))
        operations = dict(result["operations"])
        message = json.loads(operations["conversation_plan"]["message"])
        self.assertEqual(
            {
                "subject": "河口觀測",
                # Never the names, because they are words of the catalog.
                "dataset publisher": "one selected",
                "dataset data type": "one excluded",
                "dataset language": "zho",
                "dataset licence": "open",
                "dataset file access": "available",
            },
            message["search"],
        )
        self.assertEqual(
            {name: state[name] for name in CATALOG_FIELDS},
            operations["retrieve"]["conditions"],
        )

    def test_a_message_can_ask_for_a_licence(self):
        for query, topic, included in (
            ("可以商用的水質資料", "水質", ["open"]),
            ("water data for commercial use", "water", ["open"]),
            ("非商業用途的水質資料", "水質", ["open", "cc-by-nc-sa"]),
        ):
            with self.subTest(query):
                self.backend.plan = {
                    "kind": "new_search",
                    "topic": topic,
                    "roles": {"1": "include"},
                }
                self.assert_only_retrieval_conditions(
                    query, licence=format_state(included)
                )

    def test_written_book_title_is_a_catalogue_lookup(self):
        query = "《昭和六十五年的海岸踏查》書目在哪裡？"
        self.backend.plan = {
            **PLAN,
            "topic": "昭和六十五年的海岸踏查",
        }
        self.backend.scope = {"decision": "out_of_scope"}
        value = self.send(query=query).json()
        self.assertEqual(value["status"], "ok", value)
        self.assertIn("昭和六十五年的海岸踏查", value["state"]["topic"])
        self.assertIsNone(value["state"]["time"])
        self.assertIn("公開資料目錄", self.backend.calls[0][1]["query"])
        self.backend.calls.clear()
        self.backend.scope = {"decision": "unsafe"}
        value = self.send(query=query).json()
        self.assertEqual(
            (value["status"], value["reason"]), ("rejected", "unsafe")
        )
        self.assertEqual(
            REFUSAL_CALLS, [op for op, _, _ in self.backend.calls]
        )

    def test_first_search_after_readiness_uses_preloaded_facets(self):
        labels = {
            dataset_id: {"publisher": ("Bay Lab",)} for dataset_id in IDS
        }
        with patch(
            "depositarai.api.shared.catalog.read_facet_bundle",
            return_value=facet_bundle(labels),
        ) as load:
            client = self.facet_test_client()
            # Readiness includes the read, so no search has to wait for it.
            load.assert_called_once_with(self.settings)
            first = self.facet_search(client)
            self.facet_search(client)
            load.assert_called_once_with(self.settings)
        self.assertEqual(
            [{"value": "Bay Lab", "count": len(first["cards"])}],
            first["facets"]["publisher"],
        )

    def test_facet_preload_failure_does_not_block_search_or_retry_on_request(
        self,
    ):
        with patch(
            "depositarai.api.shared.catalog.read_facet_bundle",
            side_effect=RuntimeError,
        ) as load:
            client = self.facet_test_client()
            load.assert_called_once_with(self.settings)
            first = client.post(
                "/v1/turn",
                headers={"Authorization": "Bearer " + KEY},
                json={"query": "找氣候資料", "context": CLOCK},
            ).json()
            self.assertEqual("ok", first["status"])
            self.assertTrue(first["search"]["cards"])
            self.assertNotIn("facets", first["search"])
            load.assert_called_once_with(self.settings)

    def test_facet_read_beyond_readiness_deadline_supplies_labels(self):
        release = Event()
        labels = {IDS[0]: {"publisher": ("Bay Lab",)}}

        def read_labels(settings: Settings):
            self.assertEqual(self.settings, settings)
            release.wait()
            return facet_bundle(labels)

        async def preload():
            engine = FacetLabels(self.settings)
            task = engine.start_preload()
            try:
                with patch(
                    "depositarai.api.retrieval.facets.asyncio.wait_for",
                    wraps=asyncio.wait_for,
                ) as wait:
                    async with asyncio.timeout(20):
                        await engine.wait_for_preload()
                    wait.assert_awaited_once()
                self.assertFalse(task.done())
            finally:
                release.set()
            await asyncio.wait_for(task, 20)
            result = {
                "cards": [{"dataset_id": IDS[0]}],
                "applied_conditions": {},
            }
            engine.add_facets(result)
            self.assertEqual(
                [{"value": "Bay Lab", "count": 1}],
                result.get("facets", {}).get("publisher"),
            )

        with (
            patch(
                "depositarai.api.retrieval.facets.FACET_PRELOAD_SECONDS", 0.01
            ),
            patch.object(
                catalog, "read_facet_bundle", side_effect=read_labels
            ),
        ):
            asyncio.run(preload())

    def test_stalled_facet_read_leaves_startup_and_required_catalog_usable(
        self,
    ):
        entered, release, done = Event(), Event(), Event()
        self.addCleanup(release.set)
        bundle = facet_bundle(
            {dataset_id: {"publisher": ("Bay Lab",)} for dataset_id in IDS}
        )

        def read_bundle(*args: Any, **kwargs: Any):
            if not entered.is_set():
                entered.set()
                release.wait(31)
            return bundle

        original_load = FacetLabels._load_facets

        async def load_facets(engine: FacetLabels):
            await original_load(engine)
            done.set()

        backend_call = self.backend.call

        async def check_catalog(
            operation: str, payload: dict[str, Any], timeout: float
        ):
            if operation == "ready":
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                await asyncio.to_thread(catalog.sealed_bundle, self.settings)
            return await backend_call(operation, payload, timeout)

        catalog.clear()
        self.addCleanup(catalog.clear)
        with (
            patch.object(
                catalog.CatalogBundle, "load", side_effect=read_bundle
            ),
            patch.object(FacetLabels, "_load_facets", load_facets),
            patch.object(self.backend, "call", side_effect=check_catalog),
        ):
            try:
                client = self.facet_test_client()
                self.assertFalse(done.is_set())
                self.assertEqual([("ready", {}, 25)], self.backend.calls)
                search = self.facet_search(client)
                self.assertTrue(search["cards"])
                self.assertNotIn("facets", search)
            finally:
                release.set()
            self.assertTrue(done.wait(2))
            search = self.facet_search(client)
            self.assertEqual(
                [{"value": "Bay Lab", "count": len(search["cards"])}],
                search["facets"]["publisher"],
            )


def test_a_later_withdrawal_during_link_lookup_blocks_the_reply(monkeypatch):
    backend = ConversationFixture()
    engine = ConversationEngine(backend.retrieval_settings, backend)
    request = ConditionEditRequest(
        edit={"op": "repeat"},
        state={"topic": "rain", "formats": format_state(["CSV"])},
    )
    hidden = set()
    monkeypatch.setattr(
        search, "withdrawals", lambda _: SimpleNamespace(ids=hidden)
    )

    def links(settings, cards, *args):
        hidden.add(cards[1].dataset_id)
        return {}

    monkeypatch.setattr(catalog_records, "resource_links", links)
    reply = asyncio.run(engine.turn(request, "test"))
    assert hidden and reply.status == "unavailable" and reply.search is None


@pytest.mark.parametrize(
    "outcome", ["withdrawn", "unreadable", "timeout", "visible"]
)
def test_a_withdrawal_during_a_version_lookup_blocks_the_reply(
    monkeypatch, outcome
):
    backend = ConversationFixture()
    engine = ConversationEngine(backend.retrieval_settings, backend)
    hidden = set()

    def listed(_):
        if hidden and outcome == "unreadable":
            raise EligibilityError("eligibility_unavailable")
        return SimpleNamespace(ids=hidden)

    async def look_up(request, reply, settings):
        if outcome != "visible":
            hidden.add(reply.search.cards[1].dataset_id)
        if outcome == "timeout":
            raise TimeoutError
        return reply

    monkeypatch.setattr(search, "withdrawals", listed)
    monkeypatch.setattr(answer, "version_answer", look_up)
    with capture_stages(True) as trace:
        reply = asyncio.run(engine.turn(TurnRequest(query="rain"), "test"))
    assert trace is not None
    if outcome == "visible":
        assert reply.status == "ok" and reply.search is not None
        assert trace.status["Commit"] == "executed"
        assert "Commit" in trace.planning
    else:
        assert hidden and reply.status == "unavailable"
        assert reply.search is None and reply.state == SearchState()
        assert "Commit" not in trace.planning
        assert trace.status["Commit"] == "skipped"


VERSIONS = [
    {"id": IDS[0], "format": "CSV", "name": "pond_v20251203"},
    {"id": IDS[1], "format": "CSV", "name": "pond_v20260108"},
    {"id": IDS[2], "format": "PDF", "name": "pond_v20260112"},
    # Nobody knows which format this one has.
    {"id": IDS[3], "format": "", "name": "pond_v20260308"},
]


@pytest.mark.parametrize(
    ("query", "shown", "without", "found"),
    [
        ("最新版本 CSV", 1, None, "pond_v20260108"),
        ("最新版本 PDF", 1, None, "pond_v20260112"),
        ("最新版本", 1, "PDF", "pond_v20260108"),
        ("最新版本 PDF", 1, "PDF", None),
        ("2025-12 snapshot?", 1, None, "pond_v20251203"),
        ("上個月的版本呢？", 1, None, "pond_v20251203"),
        # Two formats, or two datasets, leave open which file is meant.
        ("最新版本", 1, None, None),
        ("最新版本 CSV", 2, None, None),
        # After an empty page, it is the one relevant dataset of this page.
        ("最新版本 CSV", 0, None, "pond_v20260108"),
        ("What is in the file?", 1, None, None),
    ],
)
def test_a_follow_up_names_the_file_of_the_dataset_on_the_page(
    monkeypatch, query, shown, without, found
):
    turn = _file_turn("rain")
    formats = format_state(exclude=[without]) if without else None
    state = SearchState(topic="rain", formats=formats)
    page = asyncio.run(
        ConversationEngine(turn.settings, turn.backend).turn(
            turn.request, "test"
        )
    ).model_copy(update={"state": state})
    page.search.relevant_count = 1
    key, url = page.search.cards[0].dataset_id, page.search.cards[0].url
    versions = {"dated_versions": dated_versions(url, VERSIONS)}
    files = [{**row, "url": "https://example.test/pond"} for row in VERSIONS]
    monkeypatch.setattr(
        catalog_records,
        "sealed_bundle",
        lambda _: SimpleNamespace(condition_metadata={key: versions}),
    )
    monkeypatch.setattr(
        version_file,
        "catalog_display_metadata",
        lambda *_: {key: {"resources": files}},
    )
    request = TurnRequest(
        query=query,
        context={
            "reference_time": "2026-01-01T01:00:00+08:00",
            "timezone": "Asia/Taipei",
        },
        previous_search={"query": "rain"},
        previous_dataset_ids=[c.dataset_id for c in page.search.cards[:shown]],
    )
    reply = asyncio.run(
        version_file.version_answer(request, page, turn.settings)
    )
    version = reply.version_resource
    assert (version and version.name) == found


def test_a_reopened_empty_count_reports_the_current_total(monkeypatch):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    backend = ConversationFixture()
    engine = ConversationEngine(backend.retrieval_settings, backend)
    monkeypatch.setattr(browse, "sealed_bundle", lambda _: browse_bundle())
    state = SearchState(browse=True, formats=format_state(["CSV"]))
    selection = CountSelection(
        scope=state,
        forms=["ponds"],
        reference=False,
        quoted=[],
        basis="ponds",
        lang=1,
    )
    request = ConditionEditRequest(
        state=state, edit={"op": "repeat"}, count_selection=selection
    )
    reply = asyncio.run(engine.turn(request, "test"))
    assert reply.search and not reply.search.cards
    assert reply.followup_notice == "No dataset matches: ponds."
