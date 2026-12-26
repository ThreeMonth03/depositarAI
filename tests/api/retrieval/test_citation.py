import asyncio
import dataclasses
import json
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from depositarai.api.conversation.catalog_answers import named
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.execute.periods import browse_search
from depositarai.api.conversation.turn.mentions import read_mentions
from depositarai.api.conversation.wire.turn_replies import (
    MAX_TURN_RESPONSE_BYTES,
    TurnResponse,
)
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval import index, pipeline
from depositarai.api.retrieval.results import (
    ResultError,
    ValidatedSearch,
    _card,
    validate_result,
)
from depositarai.api.retrieval.schemas import Card
from depositarai.api.shared.catalog import clear, public_keys
from depositarai.api.shared.config import Settings
from depositarai.api.shared.identifiers import verified_public_keys
from depositarai.serialization import canonical_json
from depositarai.website_backend.public_models import PublicCard
from depositarai.website_backend.upstream import _check_turn_size
from tests.support.dataset_fixtures import ConversationFixture, result
from tests.support.language_fixture import language_report
from tests.support.sealed_catalog_fixture import SealedCatalogFixture, _record
from tests.support.web_support import plain_search


def _downloads(cards: list[dict[str, Any]], locale: str):
    web = Path("web")
    node = shutil.which("node")
    if not node or not (web / "node_modules").is_dir():
        pytest.skip("requires the website build dependencies")
    # Use the actual downloadable bytes, with only the browser's save
    # operation replaced. Both locales share the same CSL JSON exporter.
    script = """
        import { rolldown } from "rolldown";
        import { readFileSync } from "node:fs";
        async function load(input) {
          const bundle = await rolldown({input});
          const { output } = await bundle.generate({
            format: "esm", codeSplitting: false,
          });
          const code = Buffer.from(output[0].code).toString("base64");
          return import("data:text/javascript;base64," + code);
        }
        const {downloadCitation} = await load("src/search/export.ts");
        const {queryTooLong} = await load("src/search/question-texts.ts");
        const {newSubmission} = await load("src/search/attempt.ts");
        globalThis.document = {
          createElement: () => ({click() {}, remove() {}}),
          body: {append() {}},
        };
        globalThis.window = {setTimeout() {}};
        const files = [];
        URL.createObjectURL = blob => {
          files.push(blob.text());
          return "";
        };
        const cards = JSON.parse(readFileSync(0, "utf8"));
        for (const card of cards) downloadCitation(card, card.url);
        const results = [];
        for (const text of await Promise.all(files)) {
          const body = newSubmission({text,topK: 5}, 0, "UTC");
          results.push([text, queryTooLong(text), body.query]);
        }
        console.log(JSON.stringify(results));
    """
    process = subprocess.run(
        [node, "--input-type=module", "-e", script],
        cwd=web,
        env={"LANG": locale, "TZ": "UTC"},
        input=json.dumps(cards),
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(process.stdout)


def _recall(
    client: Any,
    queries: Sequence[str],
    conditions: Mapping[str, Any],
    top_k: int,
    *,
    probe: bool = False,
):
    assert not probe
    # A competing dataset wins both branches. Only the exact branch can
    # retrieve every cited dataset.
    hits = [(next(iter(client.by_id)), 1.0)]
    forms = dict.fromkeys(queries, hits)
    fused, branches = pipeline._fuse_recall(
        client, queries, conditions, forms, forms, top_k
    )
    return fused, branches, False


@pytest.mark.parametrize("locale", ["zh-TW", "en"])
def test_downloaded_citations_find_their_dataset_first(monkeypatch, locale):
    async def in_memory(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    records = [
        _record(1, "river"),
        _record(2, "stream"),
        _record(3, "lake"),
        _record(4, "rain"),
    ]
    records[1].update(
        title="River gauges",
        author="Lee, A.",
        version="2.1",
        doi="10.5555/gauges.2",
    )
    records[2].update(title="湖泊水質", author="林小明", doi="10.5555/lake(2)")
    records[3].update(title="湖泊水質", author="林小明")
    records[3]["title"] += " " + records[0]["id"]
    records.append(_record(5, "long-title"))
    records[4].update(title="河川水質" * 100, author="林小明")
    built = SealedCatalogFixture(records)
    try:
        settings = Settings(
            "a" * 40,
            built.manifest_sha256,
            built.path,
            built.path / "unused",
            literal_search=True,
        )
        browse = browse_search(
            settings,
            TurnRequest(query="CSV", top_k=len(records)),
            SearchState(browse=True),
            "test",
            None,
        )
        assert browse is not None
        cards = [
            PublicCard.model_validate(card).model_dump(exclude_unset=True)
            for card in browse.model_dump()["cards"]
        ]
        files = _downloads(cards, locale)
        assert len(files) == len(records)
        backend = ConversationFixture()
        backend.retrieval_settings = settings
        backend.retrieve.side_effect = index.retrieve_from_index

        def client(bundle, excluded):
            source = SimpleNamespace(
                by_id=bundle.by_id, excluded=excluded, exact_urls=()
            )
            source.exact_recall = lambda *_: [
                (key, 1.0)
                for key, row in bundle.by_id.items()
                if row["url"] in source.exact_urls
            ]
            return source

        monkeypatch.setattr(index, "IndexClient", client)
        monkeypatch.setattr(pipeline, "retrieve_with_embedding", _recall)
        engine = ConversationEngine(settings, backend)
        for card, (text, too_long, sent) in zip(cards, files, strict=True):
            assert not too_long
            assert len(sent) <= 512
            assert json.loads(text)[0]["accessed"]["date-parts"]
            keys = verified_public_keys(public_keys(settings), text, ())
            assert {key.dataset_id for key in keys} == {card["dataset_id"]}
            request = TurnRequest(query=text, locale=locale)
            assert TurnRequest(query=sent, locale=locale) == request
            reply = asyncio.run(engine.turn(request, "test"))
            assert reply.search is not None
            assert reply.search.cards[0].dataset_id == card["dataset_id"]
            assert not read_mentions(request.query)
            assert reply.state.time is None
        assert not backend.opinion_calls
        assert all(call[0] == "retrieve" for call in backend.calls)
        # A bibliography may print neither the record ID nor its URL.
        reference = "Lee, A. (2026). River gauges. 研究室."
        assert asyncio.run(named(settings, reference)) == [records[1]["id"]]
        for language in ("zh-TW", "en"):
            reply = asyncio.run(
                engine.turn(
                    TurnRequest(query=reference, locale=language), "test"
                )
            )
            assert reply.search is not None
            assert reply.search.cards[0].dataset_id == records[1]["id"]
            assert reply.state.time is None
        # The usual site still performs its safety check. The planner
        # should have no date, publisher or topic to infer from the file.
        engine = ConversationEngine(
            dataclasses.replace(settings, literal_search=False), backend
        )
        backend.calls.clear()
        for card, (text, _, _) in zip(cards, files, strict=True):
            backend.scope = {"decision": "search"}
            reply = asyncio.run(
                engine.turn(TurnRequest(query=text, locale=locale), "test")
            )
            assert reply.search is not None
            assert reply.search.cards[0].dataset_id == card["dataset_id"]
            assert reply.state.time is None
        reply = asyncio.run(engine.turn(TurnRequest(query=reference), "test"))
        assert reply.search is not None
        assert reply.search.cards[0].dataset_id == records[1]["id"]
        assert reply.state.time is None
        url = next(
            c["url"] for c in cards if c["dataset_id"] == records[1]["id"]
        )
        doi = "https://doi.org/10.5555/gauges.2"
        for query in (
            f"{reference} {doi}",
            f"{reference} {url}",
            f"Lee, A. River gauges. 研究室. {doi}",
            f"Lee, A. River gauges. 研究室. {url}",
        ):
            reply = asyncio.run(engine.turn(TurnRequest(query=query), "test"))
            assert reply.search is not None
            assert reply.search.cards[0].dataset_id == records[1]["id"]
            assert reply.state.time is None
            assert reply.state.topic == query
        reply = asyncio.run(
            engine.turn(TurnRequest(query="（10.5555/lake(2)）；"), "test")
        )
        assert reply.search is not None
        assert reply.search.cards[0].dataset_id == records[2]["id"]
        assert reply.state.time is None
        assert reply.state.topic == "(10.5555/lake(2));"
        assert {call[0] for call in backend.calls} == {"scope", "retrieve"}
        backend.plan = {"kind": "count"}
        count = asyncio.run(
            engine.turn(
                TurnRequest(query="How many of these?", state=reply.state),
                "test",
            )
        )
        assert "1 dataset matches" in count.message
        assert "dataset reference" in count.message
        assert "10.5555/lake(2)" in count.message
        assert records[2]["id"] not in count.message
    finally:
        clear()
        built.close()


def test_citation_from_verified_catalog_on_both_card_paths():
    address = "lab" + chr(64) + "example.test"
    first = _record(1, "river")
    first.update(
        title="雲林縣河川監測",
        author=f"林小明, 水文研究室 {address} 0912-345-678",
        version="2.1",
        doi="10.5555/Gauge(2)",
        url="https://doi.org/10.5555/gauge(2)",
    )
    first["resources"][0]["version"] = "file-v3"
    first["notes"] = ""
    first["resources"][0]["description"] = "河口逐日鹽度"
    second = _record(2, "stream")
    second.update(doi="10.5555/shared", maintainer="Not the author")
    third = _record(3, "lake")
    third.update(url="doi:10.5555/SHARED", version=3)
    fourth = _record(4, "rain")
    fourth.update(
        doi="10.5555/a",
        url="https://doi.org/10.5555/b",
        author=f"{address}, 0912-345-678",
    )
    fourth["resources"][0].update(version="4", doi="10.5555/file")
    built = SealedCatalogFixture([first, second, third, fourth])
    try:
        settings = Settings(
            "a" * 40, built.manifest_sha256, built.path, built.path / "unused"
        )
        selected = browse_search(
            settings,
            TurnRequest(query="CSV", top_k=4),
            SearchState(browse=True),
            "test",
            None,
        )
        assert selected is not None
        query = "水質"
        report = language_report(
            built,
            {"query": query, "conditions": {}, "top_k": 4, "withdrawn": []},
        )
        found = ValidatedSearch.from_report(
            query, report, conditions={}, manifest_sha256=built.manifest_sha256
        )
        for cards in (found.cards(), selected.model_dump()["cards"]):
            cards.sort(key=lambda card: card["dataset_id"])
            for card in cards:
                card.setdefault("condition_status", "not_checked")
                card.setdefault("condition_parts", {})
            public = [
                PublicCard.model_validate(card).model_dump(exclude_unset=True)
                for card in sorted(cards, key=lambda row: row["dataset_id"])
            ]
            assert [card.get("citation") for card in public] == [
                {
                    "author": "林小明, 水文研究室",
                    "version": "2.1",
                    "doi": "10.5555/Gauge(2)",
                },
                None,
                {"version": "3"},
                None,
            ]
            assert public[0]["title"] == first["title"]
            assert public[0]["presentation"]["file_descriptions"] == [
                {"name": "測站 CSV", "text": "河口逐日鹽度"}
            ]
            assert public[0]["organization_title"] == "研究室"
            assert public[0]["url"].endswith("/dataset/river")
    finally:
        clear()
        built.close()


def test_citation_is_optional_and_bounded_at_the_worker_boundary():
    row = result(1, 1.0)
    assert "citation" not in validate_result(row)
    for invalid in (
        {"doi": "https://example.test/other"},
        {"author": "X" * 513},
        {"version": ["2"]},
        {"issued": "2024"},
    ):
        with pytest.raises(ResultError):
            validate_result({**row, "citation": invalid})
    fields = {
        "author": "𠀀" * 512,
        "version": "𠀀" * 512,
        "doi": "10.5555/" + "x" * 248,
    }
    assert validate_result({**row, "citation": fields})["citation"] == fields
    card = Card.model_validate(
        {
            **_card({**row, "citation": fields}, 1),
            "condition_status": "not_checked",
        }
    )
    search = plain_search().model_copy(update={"cards": [card]})
    turn = TurnResponse(
        status="degraded",
        message="Example",
        state=SearchState(topic="water"),
        search=search,
        revision="b" * 40,
    )
    limit = (
        MAX_TURN_RESPONSE_BYTES
        + len(b',"citation":')
        + len(canonical_json(fields))
        - 1
    )
    _check_turn_size(turn, limit)
    with pytest.raises(ValueError, match="upstream response limit"):
        _check_turn_size(turn, limit + 1)
