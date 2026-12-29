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
from depositarai.api.conversation.explain import (
    ExplainRequest,
    _describe_forms,
    _recall,
    explain,
)
from depositarai.api.retrieval import (
    candidates,
    facets,
    index,
    results,
    retrieval_backend,
)
from depositarai.api.retrieval.index import IndexClient
from depositarai.api.shared import catalog
from depositarai.api.shared.admission import Busy, FairQueue
from depositarai.api.shared.config import Settings
from depositarai.api.shared.stages import (
    DatasetSearchExplanation,
    StageTrace,
    capture_stages,
    current_trace,
    first_dataset_rank,
)
from depositarai.reranker.contract import rank_scores
from tests.support.dataset_fixtures import KEY, ConversationFixture, in_memory
from tests.support.private_files import private_text
from tests.support.recall_fixture import BareIndex
from tests.support.sealed_catalog_fixture import (
    SealedCatalogFixture,
    _record,
    index_response,
    indexed_documents,
)


def test_first_dataset_rank_counts_from_one_and_stops_at_first_match():
    rows = [{"dataset_id": key} for key in ("a", "b", "b")]
    assert first_dataset_rank(rows, "b") == 2
    assert first_dataset_rank(rows, "missing") is None


@pytest.fixture(scope="module")
def built():
    records = [_record(i, f"rain-{i}") for i in range(1, 64)]
    records[0]["title"] = "Nova 4.2 translations"
    records[1]["title"] = "River"
    records[1]["notes"] = "River readings"
    records[5]["notes"] = "Rain gauge"
    records[-1]["resources"][0].update(format="", mimetype="")
    catalog_copy = SealedCatalogFixture(records)
    yield catalog_copy
    catalog.clear()
    catalog_copy.close()


@pytest.fixture
def site(monkeypatch, built, tmp_path):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    monkeypatch.setattr(
        facets,
        "Thread",
        lambda target, args, daemon: SimpleNamespace(
            start=lambda: target(*args)
        ),
    )
    key = private_text(tmp_path / "key", KEY)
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
    backend.scores = list(range(4, 4 - len(backend.ids), -1))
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

        source = BareIndex()
        source.by_id, source.excluded = bundle.by_id, excluded
        source.embed, source.retrieve = embed, recall
        return source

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
    report = run(site, query="找雨量資料，只要 PDF")
    assert report["reason"] == "condition"
    assert report["condition"] == "formats"
    # The words have no part in this answer.
    assert "forms" not in report


def test_explain_refuses_the_full_line_without_a_subject_check(site):
    site.queue.used = site.queue.capacity
    with pytest.raises(Busy):
        run(site)
    assert not site.calls
    assert not site.traces


def test_publisher_exclusion_uses_the_selected_condition(site):
    site.plan["roles"] = {"1": "exclude"}
    result = run(site, query="rain not published by 研究室")
    assert result["reason"] == "condition"
    assert result["condition"] == "publisher"


def test_unknown_publisher_does_not_explain_a_loss(site):
    result = run(site, query="rain published by Unknown")
    assert result == {"reason": "shown", "rank": 1, "limit": 1}
    assert "publisher" not in site.traces[0].explanation.parts


def test_no_hit(site):
    site.hits["雨量", "lexical"] = [0]
    site.hits["雨量", "vector"] = [0]
    site.hits["snow", "lexical"] = [0]
    site.hits["snow", "vector"] = [0]
    site.english = {"topic_en": ["snow"]}
    report = run(site, "River")
    assert report["reason"] == "no_words"
    assert [row["words"] for row in report["forms"]] == [["雨量"], ["snow"]]
    assert all(not row["matched"] for row in report["forms"])


@pytest.mark.parametrize(
    ("reason", "expected"),
    [("exact", "exact"), ("version", "version"), ("no_hit", "no_words")],
)
def test_missing_words_explain_only_a_missing_hit(reason, expected):
    evidence = DatasetSearchExplanation("a", terms=["snow"], recall_limit=4)
    evidence.vector_used = True
    report = {"reason": reason}
    _describe_forms(StageTrace(), evidence, report)
    assert report["reason"] == expected
    assert report["forms"][0]["reason"] == "no_words"


def test_a_form_lists_all_its_words_in_stable_order(site):
    site.english = {"topic_en": ["rain gauge"]}
    report = run(site, "rain-6")
    translation = report["forms"][1]
    assert translation["words"] == ["gauge", "rain"]
    assert translation["matched"] == ["gauge", "rain"]


def test_words_present_without_a_hit(site):
    report = run(site, "rain-6")
    assert report["forms"][0]["matched"] == []
    assert report["forms"][1]["matched"] == ["rain"]


@pytest.fixture
def native_site(site, built, monkeypatch):
    site.requests = []
    client = IndexClient.__new__(IndexClient)
    client.bundle = built.bundle
    client.by_id = built.bundle.by_id
    client.excluded = frozenset()
    client.binding = {"index": "fixture"}
    queries = []

    def embed(forms):
        queries.extend(forms)
        return [[float(i)] * 768 for i in range(1, len(forms) + 1)]

    sources = [row for _, row in indexed_documents(built.bundle)]

    def search_index(body):
        site.requests.append(body)
        ranked = body["query"]["bool"]["must"][0]
        if "nested" in ranked:
            knn = ranked["nested"]["query"]["knn"]
            vector = next(iter(knn.values()))["vector"]
            key = queries[int(vector[0]) - 1], "vector"
        else:
            key = ranked["multi_match"]["query"], "lexical"
        selected = [sources[i] for i in site.hits.get(key, [])]
        response = index_response(
            selected[: body["size"]], index_name="fixture"
        )
        response["hits"]["total"]["value"] = len(selected)
        return response

    client._search = search_index
    client.embed = embed
    monkeypatch.setattr(index, "IndexClient", lambda *_: client)
    return site


def test_cut_and_missing_forms_do_not_enter_fusion(native_site):
    site = native_site
    site.hits["雨量", "lexical"] = list(range(21))
    site.hits["雨量", "vector"] = list(range(20))
    site.english = {"topic_en": ["rain", "rainfall"]}
    report = run(site, "rain-21", top=20)
    assert report["reason"] == "list_cut"
    assert report["list_limit"] == 20
    assert report["checked"] == 40
    assert [row["form"] for row in report["forms"]] == [
        "original",
        "translation",
        "synonym",
    ]
    assert [row["reason"] for row in report["forms"]] == [
        "list_cut",
        "no_hit",
        "no_words",
    ]
    assert report["forms"][0]["bm25"] == 21
    assert report["forms"][2]["words"] == ["rainfall"]
    assert all(body["size"] > 20 for body in site.requests)
    assert len(site.traces[0].rrf) == 20
    assert site.ids[20] not in str(site.traces[0].turn_data())


def test_only_a_successful_branch_can_explain_a_cut():
    evidence = DatasetSearchExplanation("target", recall_limit=40)
    evidence.tail["rain", "vector"] = 21
    assert _recall(evidence)["reason"] == "vector_failed"
    evidence.tail["rain", "lexical"] = 22
    assert _recall(evidence)["reason"] == "list_cut"
    evidence.exact = True
    assert _recall(evidence)["reason"] == "exact"


@pytest.mark.parametrize(
    ("version", "more"), [(6, set()), (7, {"wetlands", "water", "temp"})]
)
def test_diagnostic_words_include_all_index_fields(site, built, version, more):
    key = site.ids[0]
    row = {
        "title": "river",
        "content": "depth",
        "important_content": "station",
        "groups": ("Wetlands",),
        "resource_context": [{"columns": ["waterTemp"]}],
    }
    bundle = SimpleNamespace(
        by_id={key: row},
        condition_metadata=built.bundle.condition_metadata,
        recipe_version=version,
    )
    with capture_stages(True) as trace:
        trace.explanation = DatasetSearchExplanation(key)
        index.inspect_target(bundle, {}, None, set(), ["river depth station"])
        assert trace.explanation.words == {"river", "depth", "station"} | more


def test_a_traced_visitor_cannot_request_the_diagnostic_tail(built):
    rows = [row for _, row in indexed_documents(built.bundle)][:40]
    response = index_response(rows, index_name="fixture")
    with capture_stages(True), pytest.raises(ValueError, match="index hits"):
        index.validate_hits(
            response, built.bundle, "fixture", {}, set(), size=40
        )


def test_visitor_keeps_the_original_requests(native_site):
    site = native_site
    site.hits["雨量", "lexical"] = list(range(21))
    site.hits["雨量", "vector"] = list(range(20))
    request = ExplainRequest(dataset="rain-21", query="找雨量資料", top_k=20)
    asyncio.run(site.engine.turn(request.initial_turn(), "visitor"))
    assert len(site.requests) == 4
    assert all(body["size"] == 20 for body in site.requests)
    assert all(body["track_total_hits"] for body in site.requests)
    queries = [body["query"]["bool"]["must"][0] for body in site.requests]
    assert [
        query["multi_match"]["query"]
        for query in queries
        if "multi_match" in query
    ] == ["雨量", "rain"]
    assert sum("nested" in query for query in queries) == 2


def test_cut_in_one_form_and_reranked_in_another(native_site):
    site = native_site
    site.hits["雨量", "lexical"] = list(range(21))
    site.hits["rain", "vector"] = [20, 0, 1, 2]
    report = run(site, "rain-21")
    original, translation = report["forms"]
    assert original["reason"] == "list_cut"
    assert original["bm25"] == 21
    assert translation["reason"] == "ranking"
    assert translation["vector"] == 1
    assert report["joined_rank"] <= 4
    assert report["rank"] > report["limit"] == 2


def test_join_reserves_leaders_before_filling_the_forty(site):
    site.hits.update(
        {
            ("雨量", "lexical"): list(range(20)),
            ("雨量", "vector"): list(range(20, 40)),
            ("rain", "lexical"): list(range(40, 60)),
            ("rain", "vector"): list(range(40, 60)),
        }
    )
    report = run(site, "rain-31", top=20)
    assert report["reason"] == "candidate"
    assert report["rank"] == 42
    assert report["limit"] == 40
    assert report["forms"][0]["vector"] == 11
    assert report["forms"][0]["reason"] == "candidate"
    assert report["forms"][1]["reason"] == "no_hit"
    assert len(site.traces[0].rrf) == 40


def test_a_reserved_leader_survives_beyond_rank_forty(site):
    site.english = {"topic_en": ["rain", "rainfall"]}
    site.hits["雨量", "lexical"] = list(range(20))
    site.hits["雨量", "vector"] = list(range(20, 40))
    for branch in ("lexical", "vector"):
        site.hits["rain", branch] = list(range(20, 40))
        site.hits["rainfall", branch] = list(range(40, 60))
    report = run(site, "rain-1", top=20)
    assert site.traces[0].explanation.fusion_rank == 41
    assert report["reason"] == "shown"
    assert report["joined_rank"] == 40
    assert report["forms"][0]["reason"] == "shown"
    assert report["forms"][2]["reason"] == "no_words"


def test_no_hit_without_the_vectors_says_so(site):
    site.vector_failure = True
    report = run(site, "rain-6")
    assert report["reason"] == "vector_failed"
    assert all(row["vector"] is None for row in report["forms"])


def test_candidate_limit(site):
    report = run(site, "rain-5")
    assert report["reason"] == "candidate"
    assert report["rank"] == 5
    assert report["joined_limit"] == 4
    assert report["joined_rank"] is None


def test_ranking_limit(site):
    site.scores = [4, 3, 1, 5]
    report = run(site, "rain-3")
    assert report["reason"] == "ranking"
    assert report["rank"] == 4
    assert report["limit"] == 2
    assert report["joined_rank"] == 3
    assert all(row["reason"] == "ranking" for row in report["forms"])


def test_page_limit_and_translation(site):
    report = run(site, "River")
    assert report["reason"] == "page"
    assert report["rank"] == 2
    assert report["limit"] == 1
    assert site.traces[0].explanation.ranking_text == "rain"


def test_weaker(site):
    site.scores = [4, -12, -13, -14]
    report = run(site, site.ids[1], top=2)
    assert report["reason"] == "weaker"
    assert report["rank"] == report["limit"] == 2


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
    assert (
        run(site, query="Find Nova 5.0 translations. Exclude 4.x builds.")[
            "reason"
        ]
        == "version"
    )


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


def test_a_count_explains_its_page_without_recall(site):
    site.plan.update(kind="count", topic=None)
    query = "How many datasets?"
    report = run(site, query=query)
    assert report["outcome"] == "catalog_count"
    assert report["reason"] in {"shown", "newest"}
    assert not site.traces
    site.plan["topic"] = "River"
    assert run(site, query="How many River datasets?") == {
        "reason": "no_hit",
        "outcome": "catalog_count",
    }


def test_unknown_format_cannot_rescue_a_failed_count_subject(site):
    site.plan.update(kind="count", topic="River", roles={"CSV": "include"})
    query = "How many CSV River datasets?"
    assert run(site, "rain-63", query=query) == {
        "reason": "no_hit",
        "outcome": "catalog_count",
    }
    site.plan["topic"] = None
    assert run(site, "rain-63", query="How many CSV datasets?") == {
        "reason": "unconfirmed",
        "outcome": "catalog_count",
    }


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
    report = run(site, "rain-2", top=2)
    assert report["reason"] == "folded"
    assert report["rank"] == report["limit"] == 2
