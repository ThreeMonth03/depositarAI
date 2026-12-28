"""Run the operator command with a sealed catalog and local stand-ins."""

import asyncio
import json
import logging
from types import SimpleNamespace

import httpx
import pytest

from depositarai.api.conversation.app import create_app
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.execute import search
from depositarai.api.conversation.explain import ExplainRequest, explain
from depositarai.api.retrieval import (
    candidates,
    facets,
    index,
    results,
    retrieval_backend,
)
from depositarai.api.shared import catalog
from depositarai.api.shared.admission import Busy, FairQueue
from depositarai.api.shared.config import Settings
from depositarai.api.shared.stages import current_trace, first_dataset_rank
from depositarai.reranker.contract import rank_scores
from tests.support.dataset_fixtures import KEY, ConversationFixture
from tests.support.sealed_catalog_fixture import SealedCatalogFixture, _record


def test_first_dataset_rank_counts_from_one_and_stops_at_first_match():
    rows = [{"dataset_id": key} for key in ("a", "b", "b")]
    assert first_dataset_rank(rows, "b") == 2
    assert first_dataset_rank(rows, "missing") is None


@pytest.fixture(scope="module")
def built():
    records = [_record(i, f"rain-{i}") for i in range(1, 7)]
    records[0]["title"] = "Nova 4.2 translations"
    records[1]["title"] = "River"
    records[1]["notes"] = "River readings"
    catalog_copy = SealedCatalogFixture(records)
    yield catalog_copy
    catalog.clear()
    catalog_copy.close()


@pytest.fixture
def site(monkeypatch, built, tmp_path):
    # Run the fixture's in-memory reads on the test loop. No socket is
    # needed to wake the loop from a worker thread.
    async def read(function, *args):
        return function(*args)

    monkeypatch.setattr(asyncio, "to_thread", read)
    monkeypatch.setattr(
        facets,
        "Thread",
        lambda target, args, daemon: SimpleNamespace(
            start=lambda: target(*args)
        ),
    )
    key = tmp_path / "key"
    key.write_text(KEY)
    key.chmod(0o600)
    settings = Settings(
        "a" * 40,
        built.manifest_sha256,
        built.path,
        key,
        rerank_enabled=True,
        rerank_candidates=2,
    )
    backend = ConversationFixture()
    backend.plan["topic"] = "雨量"
    backend.english = {"topic_en": ["rain"]}
    backend.ids = sorted(built.bundle.by_id)
    backend.hits = {}
    backend.scores = [4, 3, 2, 1, 0, -1]
    titles = [built.bundle.by_id[key]["title"] for key in backend.ids]
    backend.withdrawn = set()
    backend.traces = []
    backend.vector_failure = False
    backend.withdraw_after_recall = False

    def client(bundle, excluded):
        def embed(queries):
            if backend.vector_failure:
                raise ValueError("no embedding")
            return [[1.0]] * len(queries)

        def recall(query, conditions, branch, vector):
            numbers = backend.hits.get((query, branch), [0, 1, 2, 3, 4])
            return [
                (backend.ids[i], 1.0)
                for i in numbers
                if backend.ids[i] not in excluded
                and "outside"
                not in index.condition_parts(
                    backend.ids[i],
                    bundle.condition_metadata[backend.ids[i]],
                    conditions,
                    None,
                ).values()
            ]

        return SimpleNamespace(
            by_id=bundle.by_id,
            excluded=excluded,
            area_ids=None,
            embed=embed,
            retrieve=recall,
        )

    worker = retrieval_backend.RetrievalBackend(settings=settings)

    async def call(operation, payload, timeout):
        if operation in {"retrieve", "condition_states"}:
            backend.traces.append(current_trace.get())
            result = worker.dispatch(operation, payload)
            if backend.withdraw_after_recall:
                backend.withdrawn.add(backend.ids[0])
            return result
        if operation == "rerank" and backend.scores is not None:
            return rank_scores(
                [
                    backend.scores[titles.index(text.splitlines()[0][7:])]
                    for text in payload["passages"]
                ]
            )
        return await original(operation, payload, timeout)

    original = backend.call
    backend.call = call
    monkeypatch.setattr(index, "IndexClient", client)
    monkeypatch.setattr(
        candidates,
        "withdrawals",
        lambda settings: SimpleNamespace(ids=backend.withdrawn),
    )
    monkeypatch.setattr(catalog, "withdrawals", candidates.withdrawals)
    backend.queue = FairQueue(waiting=0)
    backend.app = create_app(settings, backend, backend.queue)
    backend.engine = ConversationEngine(settings, backend, slots=backend.queue)
    backend.engine.search.facets.bundle = built.bundle
    return backend


def post(site, *, authenticated=True, **fields):
    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=site.app),
            base_url="http://testserver",
        ) as client:
            return await client.post(
                "/v1/explain-search",
                headers={"Authorization": "Bearer " + KEY}
                if authenticated
                else {},
                json={"query": "找雨量資料", "dataset": "rain-1", **fields},
            )

    return asyncio.run(send())


def test_only_authenticated_new_questions_run(site):
    assert post(site, authenticated=False).status_code == 401
    for fields in (
        {"query": " "},
        {"dataset": ""},
        {"top_k": True},
        {"state": {}},
        {"session": "private"},
    ):
        assert post(site, **fields).status_code == 422
    assert not site.calls


def test_busy_site_refuses_without_plain_search(site):
    site.queue.used = site.queue.capacity
    assert post(site).status_code == 429
    assert not site.calls
    assert site.queue.used == site.queue.capacity


def test_private_request_never_returns_or_logs_the_question(site, caplog):
    caplog.set_level(logging.INFO)
    result = post(site)
    assert result.status_code == 200
    assert result.json() == {"reason": "shown", "rank": 1, "limit": 10}
    assert "雨量" not in result.text + caplog.text
    assert site.queue.used == 0
    assert site.traces
    assert not any("session" in str(call) for call in site.calls)


def run(site, dataset="rain-1", query="找雨量資料", top=1):
    request = ExplainRequest(dataset=dataset, query=query, top_k=top)
    return asyncio.run(explain(site.engine, request, "diagnostic"))


def test_missing_name_stops_before_search(site):
    assert run(site, "missing") == {"reason": "missing"}
    assert not site.calls


def test_ambiguous_title_stops_before_search(site, monkeypatch):
    monkeypatch.setattr(catalog, "public_keys", lambda _: {})
    monkeypatch.setattr(
        catalog,
        "sealed_bundle",
        lambda _: SimpleNamespace(
            documents=[
                {"dataset_id": key, "title": "Rain"} for key in site.ids
            ]
        ),
    )
    assert run(site, "Rain") == {"reason": "ambiguous"}
    assert not site.calls


def test_withdrawn_stops_before_search(site):
    site.withdrawn.add(site.ids[0])
    assert run(site) == {"reason": "withdrawn"}
    assert not site.calls


def test_excluded_before_recall(site):
    site.plan["roles"] = {"PDF": "include"}
    assert run(site, query="找雨量資料，只要 PDF") == {
        "reason": "condition",
        "condition": "formats",
    }


def test_explain_refuses_the_full_line_without_a_subject_check(site):
    site.queue.used = site.queue.capacity
    with pytest.raises(Busy):
        run(site)
    assert not site.calls
    assert not site.traces


def test_publisher_exclusion_uses_the_selected_condition(site):
    site.plan["roles"] = {"1": "exclude"}
    result = run(site, query="rain not published by 研究室")
    assert result == {"reason": "condition", "condition": "publisher"}


def test_unknown_publisher_does_not_explain_a_loss(site):
    result = run(site, query="rain published by Unknown")
    assert result == {"reason": "shown", "rank": 1, "limit": 1}
    assert "publisher" not in site.traces[0].explanation.parts


def test_no_hit(site):
    assert run(site, "rain-6") == {"reason": "no_hit", "limit": 4}


def test_no_hit_without_the_vectors_says_so(site):
    site.vector_failure = True
    assert run(site, "rain-6") == {"reason": "vector_failed", "limit": 4}


def test_candidate_limit(site):
    assert run(site, "rain-5") == {
        "reason": "candidate",
        "rank": 5,
        "limit": 4,
    }


def test_ranking_limit(site):
    assert run(site, "rain-3") == {"reason": "ranking", "rank": 3, "limit": 2}


def test_page_limit_and_translation(site):
    assert run(site, "River") == {"reason": "page", "rank": 2, "limit": 1}
    assert site.traces[0].explanation.ranking_text == "rain"


def test_weaker(site):
    site.scores = [4, -12, -13, -14]
    assert run(site, site.ids[1], top=2) == {
        "reason": "weaker",
        "rank": 2,
        "limit": 2,
    }


def test_each_form_and_final_place(site, caplog):
    site.hits.update(
        {
            ("雨量", "lexical"): [1, 0],
            ("雨量", "vector"): [0, 1],
            ("rain", "lexical"): [1],
            ("rain", "vector"): [1, 0],
        }
    )
    site.scores = [4, 2]
    assert run(site) == {"reason": "shown", "rank": 1, "limit": 1}
    assert current_trace.get() is None
    assert "雨量" not in caplog.text
    trace = site.traces[0]
    assert trace.explanation.dataset_id == site.ids[0]
    assert trace.explanation.terms == ["雨量", "rain"]
    stages = trace.turn_data()
    assert "雨量" not in str(stages)
    trace.explanation = None
    assert trace.turn_data() == stages


def test_version(site):
    site.plan["topic"] = "Nova 5.0 translations"
    assert run(
        site, query="Find Nova 5.0 translations. Exclude 4.x builds."
    ) == {"reason": "version"}


def test_fallback_is_not_a_rerank(site):
    site.fail = "rerank"
    site.scores = None
    assert run(site) == {
        "reason": "shown",
        "rank": 1,
        "limit": 1,
        "fallback": True,
    }


def test_final_withdrawal_logs_eligibility(site, caplog, monkeypatch):
    monkeypatch.setattr(
        search, "withdrawals", lambda _: SimpleNamespace(ids={site.ids[0]})
    )
    assert run(site) == {"reason": "unavailable"}
    assert [
        json.loads(line)
        for line in caplog.messages
        if "conversation_failed" in line
    ] == [
        {
            "event": "conversation_failed",
            "stage": "eligibility_unavailable",
            "request_id": "diagnostic",
        }
    ]


def test_withdrawal_after_recall(site):
    site.withdraw_after_recall = True
    assert run(site) == {"reason": "withdrawn"}
    assert site.traces[0].rrf[0]["dataset_id"] == site.ids[0]


def test_vector_failure_leaves_only_word_hits(site):
    site.vector_failure = True
    assert run(site)["reason"] == "shown"
    assert not site.traces[0].explanation.vector_used


def test_order_without_scores(site):
    site.scores = None
    assert run(site, query="Find Nova 4.2 translations") == {
        "reason": "shown",
        "rank": 1,
        "limit": 1,
    }


def test_browse_limit(site):
    site.plan["topic"] = None
    site.plan["roles"] = {"CSV": "include"}
    assert run(site, query="只要 CSV") == {"reason": "newest", "limit": 1}
    assert not site.traces


@pytest.mark.parametrize(
    ("decision", "outcome"),
    [("unsafe", "unsafe"), ("out_of_scope", "off_topic")],
)
def test_refusal_names_its_reason_and_never_runs_recall(
    site, decision, outcome
):
    site.scope = {"decision": decision}
    assert run(site) == {
        "reason": "no_search",
        "outcome": outcome,
        "status": "rejected",
    }
    assert not site.traces


def test_a_question_without_a_subject_names_its_reason(site):
    site.plan["kind"] = "clarify"
    assert run(site) == {
        "reason": "no_search",
        "outcome": "missing_topic",
        "status": "clarification_required",
    }
    assert not site.traces


def test_a_count_that_asks_back_gives_its_status(site):
    site.plan["kind"] = "count"
    query = "How many datasets in Tainan and Taipei?"
    assert run(site, query=query) == {
        "reason": "no_search",
        "outcome": "catalog_count",
        "status": "clarification_required",
    }


def test_folded_duplicate(site, monkeypatch):
    monkeypatch.setattr(
        results,
        "card_presentation",
        lambda *args, **kwargs: {"duplicate_key": "a" * 64},
    )
    assert run(site, "rain-2", top=2) == {
        "reason": "folded",
        "rank": 2,
        "limit": 2,
    }
