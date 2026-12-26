import pytest

from depositarai.api.conversation.execute.periods import browse_search
from depositarai.api.conversation.wire.turn_replies import (
    MAX_TURN_RESPONSE_BYTES,
    TurnResponse,
)
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval.results import (
    ResultError,
    ValidatedSearch,
    _card,
    validate_result,
)
from depositarai.api.retrieval.schemas import Card
from depositarai.api.shared.catalog import clear
from depositarai.api.shared.config import Settings
from depositarai.serialization import canonical_json
from depositarai.website_backend.public_models import PublicCard
from depositarai.website_backend.upstream import _check_turn_size
from tests.support.dataset_fixtures import result
from tests.support.language_fixture import language_report
from tests.support.sealed_catalog_fixture import SealedCatalogFixture, _record
from tests.support.web_support import plain_search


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
