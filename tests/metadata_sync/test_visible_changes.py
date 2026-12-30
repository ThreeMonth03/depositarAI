"""Compare what a visitor gets from two independent, sealed catalogs."""

from collections.abc import Iterator, Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

from depositarai.api.conversation import (
    catalog_answers,
    catalog_records,
)
from depositarai.api.conversation.execute.browse import (
    CountSummary,
    CountTopic,
    browse_search,
    scan_count,
)
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.retrieval.facets import result_facets
from depositarai.api.retrieval.index import area_members, condition_parts
from depositarai.api.retrieval.schemas import Card
from depositarai.api.shared import catalog
from depositarai.api.shared.config import Settings
from depositarai.api.shared.identifiers import verified_public_keys
from depositarai.catalog.layout import SOURCE_NAME
from depositarai.catalog.manifest import verified_rows
from depositarai.website_backend.public_models import PublicCard
from tests.metadata_sync.sync_fixture import SyncFixture
from tests.support.catalog_bundle import _dataset
from tests.support.enrichment import RESOURCE_UUID


def _record():
    # Give optional CKAN fields real values, including ones read only
    # from the source. The saved record decides which inputs to vary.
    row = _dataset()
    row.update(
        isopen=True,
        doi="10.1234/Gauge",
        ark="ark:/12345/river",
        version="2",
        edition="Spring",
        url="https://doi.org/10.1234/gauge",
        spatial='{"type":"Point","coordinates":[121.5,25.0]}',
    )
    row["resources"][0].update(
        id=RESOURCE_UUID,
        state="active",
        name="rain-v20200101.csv",
        url="https://example.test/rain.csv",
        file_name="rain-2019.csv",
        version="3",
        edition="Annual",
        remarks="Checked",
        hash="example-hash",
        original_url="https://example.test/original.csv",
        ckan_url="https://example.test/ckan.csv",
        cache_url="https://example.test/cached.csv",
    )
    return row


def _inputs(
    value: Any, path: tuple[str | int, ...] = ()
) -> Iterator[tuple[str | int, ...]]:
    if isinstance(value, dict) and value:
        for key, item in value.items():
            yield from _inputs(item, (*path, key))
    elif isinstance(value, list) and value:
        for index, item in enumerate(value):
            yield from _inputs(item, (*path, index))
    else:
        yield path


def _variants(row: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    for path in _inputs(row):
        # Admission and identity must hold for both snapshots.
        if path in {("id",), ("private",), ("state",), ("type",)}:
            continue
        changed = deepcopy(row)
        parent: Any = changed
        for key in path[:-1]:
            parent = parent[key]
        field = path[-1]
        if path == ("name",):
            parent[field] = "river-survey"
        elif path == ("resources", 0, "url"):
            parent[field] = parent[field].removesuffix(".csv") + ".pdf"
        elif path[0] in ("tags", "groups"):
            parent[field] = "Hydrology"
        elif path == ("resources", 0, "state"):
            parent[field] = "deleted"
        elif isinstance(parent[field], bool):
            parent[field] = not parent[field]
        else:
            del parent[field]
        yield ".".join(map(str, path)), changed
    yield "resources", {**row, "resources": []}
    yield "doi (case)", {**row, "doi": row["doi"].lower()}
    yield "version (spelling)", {**row, "version": " 2 "}


def _settings(report: dict[str, Any]):
    path = Path(report["bundle_path"])
    return Settings("a" * 40, report["manifest_sha256"], path, path / "unused")


def _filters(settings: Settings, identifier: str, metadata: Mapping[str, Any]):
    place = "county:65000"
    conditions = {
        field: {"mode": "any", "include": [value], "exclude": []}
        for field, value in (
            ("licence", "open"),
            ("formats", "PDF"),
            ("extensions", "csv"),
            ("file_access", "available"),
            ("language", "en"),
            ("publisher", "Research Lab"),
            ("data_type", "CSV"),
        )
    }
    conditions.update(
        {
            "time": {"start": "2020", "end": "2020"},
            "place": place,
        }
    )
    return condition_parts(
        identifier, metadata, conditions, area_members(settings, place)
    )


def _counts(settings: Settings, state: SearchState):
    commercial = state.updated({"licence": {"include": ["open"]}})
    asked = {
        "commercial": (commercial, CountTopic(), "total"),
        "topic": (state, CountTopic(("dataset",)), "total"),
        "publisher": (state, CountTopic(), "top_publisher"),
        "years": (state, CountTopic(), "years"),
    }
    scans = {
        name: scan_count(settings, scope, topic, CountSummary(kind, 1, ""))
        for name, (scope, topic, kind) in asked.items()
    }
    return {name: (it.answer, it.confirmed) for name, it in scans.items()}


def _downloads(settings: Settings, identifier: str, card: Card):
    question = "Which files are available?"
    evidence = catalog_records.evidence(settings, identifier, question)
    assert evidence is not None
    selection = {
        "dataset": [],
        "status": "answer",
        "order": "as_selected",
        "citations": [
            {"resource": 1, "fields": list(catalog_answers.DATA_FIELDS)}
        ],
    }
    return (
        catalog_answers.render_answer(selection, evidence, question, True),
        catalog_records.resource_links(settings, [card], "CSV", question),
    )


def _visible(settings: Settings, identifier: str):
    state = SearchState(browse=True)
    search = browse_search(
        settings, TurnRequest(query="CSV", top_k=1), state, "test", None
    )
    assert search is not None
    [card] = search.cards
    public = PublicCard.model_validate(card.model_dump()).model_dump()
    public.pop("rank")
    public.get("presentation", {}).pop("duplicate_key", None)
    metadata = catalog.sealed_bundle(settings).condition_metadata[identifier]
    return {
        "card": public,
        "filters": _filters(settings, identifier, metadata),
        "facets": result_facets([metadata], {}),
        "counts": _counts(settings, state),
        "identifiers": verified_public_keys(
            catalog.public_keys(settings), "10.1234/Gauge ark:/12345/river", ()
        ),
        "downloads": _downloads(settings, identifier, card),
    }


class VisibleChanges(SyncFixture):
    def test_every_visible_change_reaches_the_nightly_diff(self):
        self.addCleanup(catalog.clear)
        self.addCleanup(area_members.cache_clear)
        self.rows = [_record()]
        first = self.sync()
        settings = _settings(first)
        [source] = verified_rows(
            settings.bundle_path, settings.manifest_sha256, SOURCE_NAME
        )
        identifier = source["id"]
        before = _visible(settings, identifier)
        missed = {}
        silent = {}
        for field, candidate in _variants(source):
            self.rows = [candidate]
            report = self.sync(baseline=self.baseline(first))
            after = _visible(_settings(report), identifier)
            changed = {
                item["dataset_id"] for item in report["diff"]["changed"]
            }
            visible = [key for key in before if before[key] != after[key]]
            if visible and identifier not in changed:
                missed[field] = visible
            elif not visible:
                silent[field] = identifier in changed

        self.assertIn("maintainer", silent)
        self.assertEqual(missed, {})
