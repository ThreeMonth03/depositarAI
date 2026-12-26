"""Run the operator command with a sealed catalog and local stand-ins."""

import asyncio
from types import SimpleNamespace

import pytest

from depositarai.api.conversation.execute import search
from depositarai.api.retrieval import (
    candidates,
    facets,
    index,
    retrieval_backend,
)
from depositarai.api.shared import catalog
from depositarai.api.shared.config import Settings
from depositarai.api.shared.stages import current_trace
from depositarai.operations import cli
from depositarai.operations.evaluation import explain
from depositarai.reranker.contract import rank_scores
from tests.support.dataset_fixtures import ConversationFixture
from tests.support.sealed_catalog_fixture import SealedCatalogFixture, _record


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
def site(monkeypatch, built):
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
    settings = Settings(
        "a" * 40,
        built.manifest_sha256,
        built.path,
        built.path,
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
    monkeypatch.setattr(Settings, "from_environment", lambda: settings)
    monkeypatch.setattr(explain, "ConversationBackend", lambda **kw: backend)
    monkeypatch.setattr(index, "IndexClient", client)
    monkeypatch.setattr(
        candidates,
        "withdrawals",
        lambda settings: SimpleNamespace(ids=backend.withdrawn),
    )
    monkeypatch.setattr(catalog, "withdrawals", candidates.withdrawals)
    return backend


def run(capsys, dataset="rain-1", query="找雨量資料", top=1):
    assert (
        cli.main(["explain-search", query, dataset, "--top-k", str(top)]) == 0
    )
    return capsys.readouterr().out.splitlines()


def test_missing_name_stops_before_search(site, capsys):
    assert run(capsys, "missing")[0] == "Missing from catalog"
    assert not site.calls


def test_withdrawn_and_outside(site, capsys):
    site.withdrawn.add(site.ids[0])
    lines = run(capsys, query="找雨量資料，只要 PDF")
    assert lines[0] == "Withdrawn / Excluded by formats"
    assert '"formats": "outside"' in lines[3]


def test_excluded_before_recall(site, capsys):
    site.hits = {
        key: []
        for key in (
            ("雨量", "lexical"),
            ("雨量", "vector"),
            ("rain", "lexical"),
            ("rain", "vector"),
        )
    }
    assert (
        run(capsys, query="找雨量資料，只要 PDF")[0] == "Excluded by formats"
    )


def test_no_hit(site, capsys):
    assert run(capsys, "rain-6")[0] == "No hit"


def test_candidate_limit(site, capsys):
    lines = run(capsys, "rain-5")
    assert lines[0] == "Candidate limit"
    assert '"bm25": 5' in lines[4]


def test_ranking_limit(site, capsys):
    lines = run(capsys, "rain-3")
    assert lines[0] == "Ranking limit"
    assert "rank=3, score=2" in lines[7]


def test_page_limit_and_translation(site, capsys):
    lines = run(capsys, "River")
    assert lines[0] == "Page limit"
    assert 'Text: "rain"' in lines
    assert "rank=2, score=3" in lines[7]


def test_weaker(site, capsys):
    site.scores = [4, -12, -13, -14]
    lines = run(capsys, site.ids[1], top=2)
    assert lines[0] == "Weaker match"
    assert lines[-1] == "Page: 2"


def test_each_form_and_final_place(site, capsys, caplog):
    site.hits.update(
        {
            ("雨量", "lexical"): [1, 0],
            ("雨量", "vector"): [0, 1],
            ("rain", "lexical"): [1],
            ("rain", "vector"): [1, 0],
        }
    )
    site.scores = [4, 2]
    lines = run(capsys)
    assert lines[0] == "Shown"
    assert lines[4:6] == [
        '{"text": "雨量", "bm25": 2, "vector": 1}',
        '{"text": "rain", "bm25": null, "vector": 2}',
    ]
    assert lines[-1] == "Page: 1"
    assert current_trace.get() is None
    assert "雨量" not in caplog.text
    trace = site.traces[0]
    assert trace.explanation.dataset_id == site.ids[0]
    assert trace.explanation.terms == ["雨量", "rain"]
    stages = trace.turn_data()
    assert "雨量" not in str(stages)
    trace.explanation = None
    assert trace.turn_data() == stages


def test_version(site, capsys):
    site.plan["topic"] = "Nova 5.0 translations"
    lines = run(
        capsys, query="Find Nova 5.0 translations. Exclude 4.x builds."
    )
    assert lines[0] == "Excluded version"


def test_fallback_is_not_a_rerank(site, capsys):
    site.fail = "rerank"
    site.scores = None
    lines = run(capsys)
    assert "Rerank: fallback, rank=None, score=None" in lines


def test_final_withdrawal_logs_eligibility(site, capsys, caplog, monkeypatch):
    monkeypatch.setattr(
        search, "withdrawals", lambda _: SimpleNamespace(ids={site.ids[0]})
    )
    assert run(capsys)[0] == "Search unavailable (none)"
    assert caplog.text.count("stage=eligibility_unavailable") == 1


def test_missing_settings_name_the_required_environment(capsys, monkeypatch):
    def unavailable():
        raise ValueError

    monkeypatch.setattr(Settings, "from_environment", unavailable)
    assert cli.main(["explain-search", "rain", "rain-1"]) == 1
    assert "search API" in capsys.readouterr().out


def test_withdrawal_after_recall(site, capsys):
    site.withdraw_after_recall = True
    lines = run(capsys)
    assert lines[0] == "Withdrawn"
    assert "Candidate: 1, exact=False" in lines
    assert lines[-1] == "Page: None"


def test_vector_failure_leaves_only_word_hits(site, capsys):
    site.vector_failure = True
    lines = run(capsys)
    assert lines[0] == "Shown"
    assert '"bm25": 1, "vector": "unused"' in lines[4]


def test_order_without_scores(site, capsys):
    site.scores = None
    lines = run(capsys, query="Find Nova 4.2 translations")
    assert "Rerank: applied, rank=1, score=None" in lines


def test_browse_limit(site, capsys):
    site.plan["topic"] = None
    lines = run(capsys, query="只要 CSV")
    assert lines[0] == "Outside the newest results"
    assert '"formats": "match"' in lines[3]
    assert not site.traces


def test_refusal_never_runs_recall(site, capsys):
    site.scope = {"decision": "unsafe"}
    assert run(capsys)[0] == "Search rejected (unsafe)"
    assert not site.traces


def test_folded_duplicate(site, capsys, monkeypatch):
    monkeypatch.setattr(
        index,
        "card_presentation",
        lambda *args, **kwargs: {"duplicate_key": "a" * 64},
    )
    lines = run(capsys, "rain-2", top=2)
    assert lines[0] == "Folded duplicate"
    assert lines[-1] == "Page: 2"
