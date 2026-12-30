"""Check that a quote comes from the catalog used for the search."""

import asyncio
from pathlib import Path

import pytest

from depositarai.api.conversation import file_quotes
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.turn_replies import TRACE_ONLY
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.config import Settings
from depositarai.website_backend.public_reply import browser_turn
from tests.api.conversation.fixtures.quotes import (
    PONDS,
    entry,
    operations,
    pick,
    projected_backend,
)
from tests.support.dataset_fixtures import in_memory
from tests.support.projection import make_bundle


def search_projection(
    root: Path, bundle, term: str, monkeypatch: pytest.MonkeyPatch
):
    (path,) = (root / "bundles").glob("sha256-*")
    settings = Settings("a" * 40, bundle.manifest_sha256, path, path / "key")
    backend = projected_backend(settings, bundle, term, monkeypatch)
    engine = ConversationEngine(settings, backend)
    result = asyncio.run(engine.turn(TurnRequest(query=term), "test"))
    assert result.status == "ok"
    return engine, backend, result


def public_file_reply(engine, backend, hit, term: str):
    backend.plan = {"kind": "record_question"}
    backend.catalog_answer["status"] = "needs_file_contents"
    backend.file_quotes = pick(term)
    request = TurnRequest(
        query=f"How does the first dataset use a {term}?",
        state=hit.state,
        previous_dataset_ids=[card.dataset_id for card in hit.search.cards],
    )
    answer = asyncio.run(engine.turn(request, "test"))
    return browser_turn(
        {
            "version": 2,
            "result": answer.model_dump(exclude=TRACE_ONLY),
            "context_used": {
                "reference_date": "2026-01-02",
                "timezone": "UTC",
            },
        },
        engine.settings.key_file,
        current=True,
    )["result"]


def test_a_pdf_hit_links_its_passage_only_in_the_catalog_that_read_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(asyncio, "to_thread", in_memory)
    term = "fluorometer"
    sentence = "A fluorometer measured the concentration of chlorophyll."
    text = "The field team recorded the weather at each site. " * 10 + sentence
    pdf = entry("dataset-1", 2, "methods.pdf", "PDF", text)
    other = entry("dataset-1", 1, "sites.pdf", "PDF", "Locations")
    root = tmp_path / "first"
    root.mkdir()
    bundle = make_bundle(root, count=2, resource_context={PONDS: [other, pdf]})
    engine, backend, hit = search_projection(root, bundle, term, monkeypatch)
    (card,) = hit.search.cards
    assert card.dataset_id == PONDS
    assert term not in card.model_dump_json()
    assert card.resource_context[1].excerpt.endswith("The field team...")
    reply = public_file_reply(engine, backend, hit, term)
    assert reply["status"] == "ok"
    (offered,) = [
        p for op, p, _ in backend.calls if op == file_quotes.OPERATION
    ]
    (passage,) = [p for p in offered["passages"] if term in p["text"]]
    assert sentence in passage["text"]
    (quote,) = reply["quotes"]
    assert quote["dataset_id"] == PONDS
    assert quote["text"] == passage["text"]
    assert quote["text"] in text
    assert quote["file"] == {
        "format": "PDF",
        "name": "methods.pdf",
        "url": pdf["context"]["url"],
    }

    # The file still exists, but the next extraction yielded no text.
    root = tmp_path / "next"
    root.mkdir()
    context = pdf["context"]
    resource = {
        "id": context["resource_id"],
        "name": context["name"],
        "format": "PDF",
        "url": context["url"],
    }
    bundle = make_bundle(
        root, count=2, overrides={1: {"resources": [resource]}}
    )
    engine, backend, fresh = search_projection(root, bundle, term, monkeypatch)
    assert fresh.search.cards == []
    # Even a question carrying the earlier hit must use the new binding.
    reply = public_file_reply(engine, backend, hit, term)
    assert reply["status"] == "rejected"
    assert not reply.get("quotes")
    assert sentence not in str(reply)
    assert file_quotes.OPERATION not in operations(backend)
