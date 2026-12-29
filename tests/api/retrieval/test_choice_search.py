"""Search a sealed catalog by a choice, with the retrieval code itself.

Only the models and the index server are replaced. The stand-in for the
server applies the filters of a request, as OpenSearch does, and no more.
"""

import asyncio
import json
import unittest
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from depositarai.api.conversation import cues
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.retrieval import index, retrieval_backend
from depositarai.api.retrieval.candidates import SearchHints
from depositarai.api.retrieval.retrieval_backend import RetrievalBackend
from depositarai.api.retrieval.schemas import RetrievalRequest
from depositarai.api.shared.backend_contract import (
    BackendFailure,
    CallDeadline,
)
from depositarai.api.shared.config import Settings
from depositarai.catalog import embedding, steps
from depositarai.catalog.build import identity
from depositarai.catalog.choices import CKAN_CHOICES
from depositarai.catalog.index_name import catalog_index
from depositarai.catalog.resources import publisher_url
from depositarai.reranker.contract import rank_scores
from tests.support.conversation_http import ConversationHTTPCase
from tests.support.dataset_fixtures import (
    ConversationFixture,
    condition_document,
    formats,
    in_memory,
    result,
)
from tests.support.sealed_catalog_fixture import (
    SealedCatalogFixture,
    _record,
    indexed_documents,
    search_index,
)

# The licence of each dataset, and whether the site calls it open.
LICENCES = {
    "by": ("cc-by", True),
    "by-nc-sa": ("cc-by-nc-sa", False),
    "taiwan": ("twogd", True),
    "zero": ("cc-zero", True),
    "unspecified": ("notspecified", False),
    "other": ("other", False),
}


def test_removal_example_uses_the_confirmed_format():
    doc = result(1, 1.0)
    doc["resource_formats"] = ["XLSX"]
    meta = condition_document()
    meta["resource_evidence"] = [
        {
            "declared": "CSV",
            "extensions": ["xlsx"],
            "content": "CSV",
            "link": None,
        }
    ]
    example = retrieval_backend._example("time", doc, meta)
    assert example["resource_formats"] == ["CSV"]


class IndexServer(index.IndexClient):
    embedding_transport = object()

    def __init__(self, bundle, excluded, *, recorder):
        self.bundle, self.excluded = bundle, excluded
        self.binding = {"index": catalog_index(bundle.bundle_id)}
        self.by_id = bundle.by_id
        self.recorder = recorder

    def json_request(
        self, transport, url, payload=None, *, authorization=None
    ):
        if url.endswith("/api/tags"):
            return {
                "models": [
                    {"name": embedding.MODEL, "digest": embedding.MODEL_DIGEST}
                ]
            }
        assert url.endswith("/api/embed")
        inputs = payload["input"]
        self.recorder.embeddings.append(inputs)
        return {
            "model": embedding.MODEL,
            "embeddings": [[0.1] * embedding.DIMENSIONS for _ in inputs],
        }

    def _search(self, body):
        self.recorder.requests.append(body)
        return search_index(
            body, indexed_documents(self.bundle), self.binding["index"]
        )


class RealRetrieval(ConversationFixture):
    operations = RetrievalBackend.operations & {
        "retrieve",
        "condition_states",
        "filter_suggestions",
    }

    def __init__(self, settings):
        super().__init__()
        self.worker = RetrievalBackend(settings=settings)
        self.requests = []
        self.embeddings = []

    async def call(self, operation, payload, timeout):
        if operation not in self.operations and operation != "rerank":
            return await super().call(operation, payload, timeout)
        self.record(operation, payload, timeout)
        if operation == "rerank":
            return rank_scores([1.0] * len(payload["passages"]))
        return self.worker._exchange(operation, json.dumps(payload).encode())


class SealedSearch(unittest.TestCase):
    settings = Settings(
        "a" * 40, "b" * 64, Path("catalog"), Path("key"), True, 20
    )

    def setUp(self):
        super().setUp()

        self.enterContext(patch("asyncio.to_thread", in_memory))

    def publish(self, records, *, recipe=identity.RECIPE_VERSION):
        """Search these CKAN records from now on."""
        rows = [
            _record(number, name) | record
            for number, (name, record) in enumerate(records.items(), 1)
        ]
        known = [step for step in steps.STEPS if step.since <= recipe]
        with (
            patch.object(steps, "STEPS", known),
            patch.object(identity, "RECIPE_VERSION", recipe),
        ):
            built = SealedCatalogFixture(rows)
        self.addCleanup(built.close)
        self.settings = replace(
            self.settings,
            bundle_path=built.path,
            manifest_sha256=built.manifest_sha256,
        )
        self.backend = RealRetrieval(self.settings)
        self.enterContext(
            patch.object(
                index,
                "IndexClient",
                partial(IndexServer, recorder=self.backend),
            )
        )
        self.enterContext(
            patch.object(index, "service_address", return_value="")
        )
        self.engine = ConversationEngine(self.settings, self.backend)
        self.engine.search.facets.bundle = built.bundle
        self.requests = self.backend.requests
        self.addCleanup(index.area_members.cache_clear)


class AlternativeTests(SealedSearch):
    def test_punctuation_between_han_characters_survives_worker_checks(self):
        self.publish({"river": {"title": "河川水質"}})
        for query, translation in (("水-質", None), ("water", "水-質")):
            with self.subTest(query=query):
                request = RetrievalRequest(query=query, query_zh=translation)
                response = asyncio.run(
                    self.engine.search.search(request, "test")
                )
                self.assertEqual("ok", response["status"])
                [card] = response["cards"]
                self.assertEqual("河川水質", card["title"])

    def test_joined_hangul_survives_worker_checks(self):
        self.publish({"river": {"title": "가"}})
        request = RetrievalRequest(query="ㄱ\u200dㅏ")
        response = asyncio.run(self.engine.search.search(request, "test"))
        self.assertEqual("ok", response["status"])
        [card] = response["cards"]
        self.assertEqual("가", card["title"])

    def test_excluded_versions_cannot_supply_alternatives(self):
        def dataset(name, title):
            return {
                "title": title,
                "organization": {"title": name, "id": name, "name": name},
            }

        self.publish(
            {
                "one": dataset("bay", "Nova 5.0 translations"),
                "two": dataset("hill", "Nova 4.2 translations"),
                "three": dataset("city", "Nova 5.0 translations"),
            }
        )
        request = RetrievalRequest(
            query="Nova translations",
            conditions={"publisher": formats(["bay"])},
        )
        exclude = cues.version_exclusion("Find Nova 5.0 docs, not 4.x builds")
        reply = asyncio.run(
            self.engine.search.search(
                request, "a" * 32, hints=SearchHints(exclude_version=exclude)
            )
        )
        self.assertEqual(["city"], reply["alternatives"]["publisher"])

    def test_a_second_publisher_costs_no_further_index_request(self):
        def dataset(name, title):
            return {
                "title": title,
                "organization": {"title": name, "id": name, "name": name},
            }

        self.publish(
            {
                "one": dataset("bay", "Rain"),
                "two": dataset("hill", "Rain"),
                "three": dataset("city", "Sun"),
            }
        )
        request = RetrievalRequest(
            query="Rain", conditions={"publisher": formats(["bay"])}
        )
        reply = asyncio.run(self.engine.search.search(request, "a" * 32))
        self.assertEqual(2, len(self.requests))
        operations = [op for op, _, _ in self.backend.calls]
        self.assertEqual(
            ["retrieve", "condition_states", "rerank"], operations
        )
        self.assertEqual(
            [{"value": "bay", "count": 1}], reply["facets"]["publisher"]
        )
        self.assertEqual(["hill"], reply["alternatives"]["publisher"])


class ChoiceSearchTests(SealedSearch, ConversationHTTPCase):
    def publish(self, records, *, recipe=identity.RECIPE_VERSION):
        super().publish(records, recipe=recipe)
        # The labels of the catalog are loaded here.
        self.client = self.facet_test_client()

    def test_a_catalog_from_before_a_step_does_not_offer_its_condition(self):
        """The new code runs on the old catalog until the next refresh."""
        entry = _record(1, "one")["resources"][0]
        records = {
            "linked": {"resources": [entry]},
            "closed": {"resources": [{**entry, "description": "未公開"}]},
            "empty": {"resources": []},
        }
        self.publish(records, recipe=3)
        search = self.search("找水質資料")
        self.assertNotIn("file_access", search["facets"])
        self.assertIn("licence", search["facets"])
        self.assertFalse(any("notes" in card for card in search["cards"]))
        for query, role, phrase in (
            ("可以下載的水質資料", "include", "可以下載"),
            ("water data that I can download", "include", "can download"),
            ("水質資料，不要可以下載的", "unsure", "可以下載"),
        ):
            with self.subTest(query):
                reply = self.reply(query, roles={phrase: role})
                self.assertNotIn("file_access", reply["state"])
                # No condition is left, so no result is uncertain.
                cards = reply["search"]["cards"]
                self.assertEqual(
                    ["not_checked"] * len(records),
                    [card["condition_status"] for card in cards],
                )
                # It names no button, because the page doesn't show one.
                self.assertEqual(
                    [f"未套用的條件：{phrase}。"], reply["notices"]
                )

    def reply(self, query, state=None, **plan):
        topic = "water" if query.isascii() else "水質"
        self.backend.plan = {"kind": "new_search", "topic": topic, **plan}
        reply = self.send(query=query, state=state or {})
        self.assertEqual(200, reply.status_code, reply.text)
        return reply.json()

    def search(self, query, state=None, **plan):
        search = self.reply(query, state, **plan)["search"]
        # The page shows no more than five cards, and here it shows them all.
        self.assertEqual(search["candidate_count"], len(search["cards"]))
        return search

    def cards(self, query, state=None, **plan):
        return self.search(query, state, **plan)["cards"]

    def found(self, query, state=None, **plan):
        """Return the names of the matches and of the unconfirmed datasets."""
        names = {"match": set(), "unknown": set()}
        for card in self.cards(query, state, **plan):
            name = card["url"].rsplit("/", 1)[-1]
            names[card["condition_status"]].add(name)
        return names["match"], names["unknown"]

    def test_incomplete_index_pages_cannot_become_empty_answers(self):
        self.publish({"one": {}})
        self.backend.english = {"topic_en": ["water"]}
        original = IndexServer._search

        def search(client, body):
            vector = "nested" in body["query"]["bool"]["must"][0]
            reply = original(client, body)
            if vector in broken:
                reply["hits"]["hits"] = []
                reply.update(fault)
            return reply

        with patch.object(IndexServer, "_search", search):
            for fault in (
                {"timed_out": True},
                {"_shards": {"total": 2, "successful": 1, "failed": 1}},
                {"error": {"type": "unavailable"}},
                {},
            ):
                for broken in ({False}, {True}, {True, False}):
                    with self.subTest(fault=fault, broken=broken):
                        reply = self.send()
                        if False in broken:
                            self.assertEqual(503, reply.status_code)
                            self.assertIsNone(reply.json()["search"])
                        else:
                            self.assertEqual(200, reply.status_code)
                            result = reply.json()["search"]
                            self.assertEqual(1, len(result["cards"]))
                            self.assertIn(
                                "vector_recall_unavailable",
                                result["warnings"],
                            )

    def test_every_choice_leaves_out_the_other_datasets(self):
        for choice in CKAN_CHOICES:
            names = [*choice.value_labels.keys() - choice.groups.keys()]
            one, two = sorted(names)[:2] or ("Bay Lab", "Hill Lab")
            owner, _, field = choice.source.rpartition(".")
            # A record has one text or a list of them.
            text = owner or type(_record(1, "one").get(field)) is str
            records = {}
            for name, value in (("one", one), ("two", two)):
                declared = {field: value if text else [value]}
                records[name] = {owner: declared} if owner else declared
            self.publish(records)
            for group, matches in (
                (formats([one]), {"one"}),
                (formats([one, two]), {"one", "two"}),
                (formats(exclude=[one]), {"two"}),
            ):
                state = {"topic": "水質", choice.name: group}
                with self.subTest(choice.name, group=group):
                    self.assertEqual(
                        (matches, set()),
                        self.found("找水質資料", state, kind="refine"),
                    )

    def test_a_licence_brings_back_its_datasets_and_no_others(self):
        self.publish(
            {
                name: {"license_id": licence, "isopen": is_open}
                for name, (licence, is_open) in LICENCES.items()
            }
        )
        for query, roles, *matches in (
            ("CC BY 的水質資料", {"CC BY": "include"}, "by"),
            (
                "CC BY 或 CC0 的水質資料",
                {"CC BY": "include", "CC0": "include"},
                "by",
                "zero",
            ),
            (
                "可以商用的水質資料",
                {"可以商用": "include"},
                "by",
                "taiwan",
                "zero",
            ),
            # The narrower of the two decides.
            (
                "可以商用的 CC BY 水質資料",
                {"可以商用": "include", "CC BY": "include"},
                "by",
            ),
            (
                "只要可以商用的 CC BY 水質資料",
                {"可以商用": "include", "CC BY": "include"},
                "by",
            ),
            (
                "non-commercial CC BY-NC-SA water data",
                {"non-commercial": "include", "CC BY-NC-SA": "include"},
                "by-nc-sa",
            ),
            # Nobody publishes under GFDL here, so it decides nothing.
            (
                "可以商用的 GFDL 水質資料",
                {"可以商用": "include", "GFDL": "include"},
                "by",
                "taiwan",
                "zero",
            ),
            (
                "water data for non-commercial use",
                {"non-commercial use": "include"},
                *("by", "by-nc-sa", "taiwan", "zero"),
            ),
            (
                # A question can't leave out a licence. A notice says so.
                "可以商用的水質資料，但不要 CC BY",
                {"可以商用": "include", "CC BY": "exclude"},
                *("by", "taiwan", "zero"),
            ),
        ):
            with self.subTest(query):
                self.assertEqual(
                    ({*matches}, {"unspecified"}),
                    self.found(query, roles=roles),
                )

    def test_a_dataset_without_a_file_says_so_and_can_be_left_out(self):
        entry = _record(1, "one")["resources"][0]
        linked = {**entry, "url": "https://example.org/a.csv"}
        closed = {**entry, "description": "未公開，意者請洽研究室"}
        self.publish(
            {
                "linked": {"resources": [linked]},
                "closed": {"resources": [closed]},
                "no-publisher": {"resources": [closed], "organization": None},
                "empty": {"resources": []},
            }
        )
        self.assertEqual(
            {
                "linked": "available",
                "closed": "on_request",
                "no-publisher": "on_request",
                "empty": "none",
            },
            {
                card["url"].rsplit("/", 1)[-1]: card["file_access"]
                for card in self.cards("找水質資料")
            },
        )
        asked = {"condition": "file_access", "value": "on_request"}
        self.assertEqual(
            {
                "linked": None,
                "closed": [{**asked, "url": publisher_url("lab")}],
                "no-publisher": [asked],
                "empty": [{**asked, "value": "none"}],
            },
            {
                card["url"].rsplit("/", 1)[-1]: card.get("notes")
                for card in self.cards("找水質資料")
            },
        )
        for query in ("可以下載的水質資料", "water data I can download"):
            with self.subTest(query):
                self.assertEqual(
                    ({"linked"}, set()),
                    self.found(query, roles={"1": "include"}),
                )
        self.assertIn("file_access", self.search("找水質資料")["facets"])
        for include, exclude, *matches in (
            (["on_request"], [], "closed", "no-publisher"),
            ([], ["on_request"], "linked", "empty"),
        ):
            with self.subTest(include=include, exclude=exclude):
                group = formats(include, exclude=exclude)
                state = {"topic": "水質", "file_access": group}
                self.assertEqual(
                    ({*matches}, set()),
                    self.found("找水質資料", state, kind="refine"),
                )


MAP = "bbox:121.0000000,24.0000000,122.0000000,25.0000000"


class FilterSuggestionTests(SealedSearch):
    def test_each_condition_only_removes_proven_misses_before_ranking(self):
        inside = {
            "start_time": "2020",
            "end_time": "2020",
            "spatial": {"type": "Point", "coordinates": [121.5, 24.5]},
            "language": ["eng"],
        }
        self.publish(
            {
                "first": inside,
                "outside": {
                    "start_time": "2017",
                    "end_time": "2017",
                    "spatial": {"type": "Point", "coordinates": [130, 24.5]},
                    "language": ["zho"],
                    "organization": {
                        "id": "bay",
                        "name": "bay",
                        "title": "Bay",
                    },
                    "license_id": "cc-zero",
                    "license_title": "CC0",
                    "resources": [
                        {"format": "PDF", "url": "https://example.org/a.pdf"}
                    ],
                },
                "second": inside,
                "unknown": {
                    "organization": None,
                    "license_id": "notspecified",
                    "license_title": "",
                    "resources": [{"name": "readings", "format": ""}],
                },
            }
        )
        ranker = self.engine.search.reranker
        with patch.object(
            ranker, "rerank_candidates", wraps=ranker.rerank_candidates
        ) as rank:
            state = {"topic": "water"}
            baseline = self.search(state)["cards"]
            keys = [card["dataset_id"] for card in baseline]
            self.assertEqual([_record(n, "")["id"] for n in range(1, 5)], keys)
            # The last record has no publisher and is known to have no
            # downloadable file. Its other facts are unconfirmed.
            for field, value, last in (
                ("formats", formats(["CSV"]), "unknown"),
                ("time", {"start": "2020", "end": "2020"}, "unknown"),
                ("place", MAP, "unknown"),
                ("publisher", formats(["研究室"]), "outside"),
                ("licence", formats(["cc-by"]), "unknown"),
                ("language", formats(["eng"]), "unknown"),
                ("file_access", formats(["none"]), "match"),
            ):
                with self.subTest(field):
                    self.requests.clear()
                    cards = self.search({**state, field: value})["cards"]
                    if field == "place":
                        lookups = [
                            b for b in self.requests if b["_source"] is False
                        ]
                        self.assertEqual(1, len(lookups))
                    expected = [keys[0], keys[2]]
                    statuses = ["match", "match"]
                    if last != "outside":
                        expected.append(keys[3])
                        statuses.append(last)
                    rows = rank.call_args.args[1].rows
                    # Map recall reads the unlocated rows first, then the
                    # in-area list. Both lists preserve their own order.
                    before_rank = (
                        expected[-1:] + expected[:-1]
                        if field == "place"
                        else expected
                    )
                    self.assertEqual(
                        before_rank, [r["dataset_id"] for r in rows]
                    )
                    self.assertEqual(
                        expected, [c["dataset_id"] for c in cards]
                    )
                    self.assertEqual(
                        statuses,
                        [card["condition_status"] for card in cards],
                    )
                    self.assertEqual(
                        [{field: c["condition_status"]} for c in cards],
                        [c["condition_parts"] for c in cards],
                    )

    def search(self, state, **kwargs):
        request = ConditionEditRequest(
            edit={"op": "repeat"}, state=state, **kwargs
        )
        reply = asyncio.run(self.engine.turn(request, "test"))
        self.assertEqual("ok", reply.status, reply)
        return reply.model_dump()["search"]

    def test_empty_search_uses_each_part_and_both_numbers(self):
        self.publish(
            {
                name: {"title": title, "notes": notes, "resources": []}
                for name, title, notes in (
                    ("bees", "都市花園", "養蜂"),
                    ("hives", "養蜂", ""),
                    ("gauges", "River monitoring", "water quality"),
                    ("quakes", "Earthquake", ""),
                    ("shocks", "Earthquakes", ""),
                    ("data", "Earthquake data", ""),
                )
            }
        )
        for topic, expected in (
            ("養蜂 都市", 1),
            ("養蜂資料", 2),
            ('"water quality" rivers', 1),
            ("earthquakes", 3),
            ("earthquake", 3),
        ):
            with self.subTest(topic=topic):
                state = {"topic": topic, "file_access": formats(["available"])}
                (offer,) = self.search(state)["filter_suggestions"]
                self.assertEqual(expected, offer["count"])

    def test_one_removal_counts_only_the_topic(self):
        topic = {"title": "水質觀測"}
        entry = _record(1, "one")["resources"][0]
        linked = [{**entry, "url": "https://example.org/a.csv"}]
        self.publish(
            {
                "title": {**topic, "resources": []},
                "tag": {"tags": [{"name": "水質"}], "resources": []},
                "keyword": {"keywords": ["水質"], "resources": []},
                "notes": {"notes": "水質", "resources": []},
                "other": {
                    **topic,
                    "organization": {"title": "別處"},
                    "resources": linked,
                },
                "both": {
                    **topic,
                    "organization": {"title": "別處"},
                    "resources": [],
                },
                "already": {**topic, "resources": linked},
            }
        )
        state = {
            "topic": "水質",
            "file_access": formats(["available"]),
            "publisher": formats(["研究室"]),
        }
        search = self.search(state)
        access, publisher = search["filter_suggestions"]
        self.assertEqual(
            ("file_access_include", 2), (access["group"], access["count"])
        )
        self.assertEqual(
            ("publisher_include", 1), (publisher["group"], publisher["count"])
        )
        self.assertTrue(access["example"]["url"].endswith("/title"))
        self.assertTrue(publisher["example"]["url"].endswith("/other"))
        self.assertEqual(3, len(self.requests))
        self.assertEqual(
            1, sum(op == "rerank" for op, *_ in self.backend.calls)
        )

    def test_all_helpful_removals_and_no_guess_for_a_missing_subject(self):
        linked = _record(1, "one")["resources"][0]
        linked["url"] = "https://example.org/a.csv"
        topic = {"title": "Typhoons", "language": ["eng"]}
        self.publish(
            {
                "a": {**topic, "organization": None, "resources": [linked]},
                "b": {**topic, "organization": None, "resources": [linked]},
                "c": {**topic, "resources": []},
                "d": {**topic, "resources": []},
                "e": {**topic, "resources": []},
                "f": {**topic, "language": ["zho"], "resources": [linked]},
            }
        )
        state = {
            "topic": "typhoons",
            "publisher": formats(["研究室"]),
            "file_access": formats(["available"]),
            "language": formats(["eng"]),
        }
        access, publisher, language = self.search(state)["filter_suggestions"]
        self.assertEqual("file_access_include", access["group"])
        self.assertEqual(3, access["count"])
        self.assertEqual(["none"], access["example"]["values"])
        self.assertEqual(2, publisher["count"])
        self.assertTrue(publisher["example"]["url"].endswith("/a"))
        self.assertEqual(1, language["count"])
        self.assertEqual(["zho"], language["example"]["values"])
        state["topic"] = "rainfall"
        self.assertEqual([], self.search(state)["filter_suggestions"])

    def test_four_largest_counts_in_one_request(self):
        topic = {
            "title": "Rain",
            "language": ["eng"],
            "start_time": "2022",
            "end_time": "2022",
        }
        changes = [
            {"organization": None},
            {"language": ["zho"]},
            {"start_time": "2020", "end_time": "2020"},
            {"license_id": "other"},
            {
                "resources": [
                    {
                        **_record(1, "a")["resources"][0],
                        "format": "PDF",
                        "mimetype": "application/pdf",
                    }
                ]
            },
        ]
        self.publish(
            {
                f"row-{n}-{i}": {**topic, **change}
                for n, change in enumerate(changes, 1)
                for i in range(n)
            }
        )
        state = {
            "topic": "rain",
            "publisher": formats(["研究室"]),
            "language": formats(["eng"]),
            "time": {"start": "2022", "end": "2022"},
            "licence": formats(["cc-by"]),
            "formats": formats(["CSV"]),
        }
        offers = self.search(state)["filter_suggestions"]
        self.assertEqual(
            [
                ("formats_include", 5),
                ("licence_include", 4),
                ("time", 3),
                ("language_include", 2),
            ],
            [(item["group"], item["count"]) for item in offers],
        )
        self.assertEqual(3, len(self.requests))
        self.assertNotIn("aggs", self.requests[-1])
        self.assertEqual(4, sum("example" in item for item in offers))
        ids = self.requests[-1]["query"]["bool"]["filter"][-1]["ids"]["values"]
        self.assertEqual(11, len(ids))
        self.assertEqual(11, len(set(ids)))
        self.assertNotIn(_record(1, "a")["id"], ids)

    def test_partial_or_wrong_examples_do_not_discard_counts(self):
        self.publish({"one": {"title": "Water"}})
        state = {"topic": "water", "formats": formats(["PDF"])}
        original = IndexServer._search

        def broken(client, body):
            response = original(client, body)
            if "should" in body["query"]["bool"]:
                if defect == "timeout":
                    raise TimeoutError
                if defect == "partial":
                    response["timed_out"] = True
                else:
                    response["hits"]["hits"][0]["_source"]["url"] = "bad"
            return response

        for defect in ("partial", "wrong", "timeout"):
            with (
                self.subTest(defect=defect),
                patch.object(IndexServer, "_search", broken),
            ):
                search = self.search(state)
                self.assertEqual([], search["cards"])
                self.assertEqual(
                    [{"group": "formats_include", "count": 1}],
                    search["filter_suggestions"],
                )

    def test_suggestions_leave_time_for_the_reply_after_retrieval(self):
        self.publish({"one": {"title": "Typhoons"}})
        state = {"topic": "typhoons", "publisher": formats(["研究室"])}
        clock = [0.0]
        call = self.backend.call

        async def spend(operation, payload, timeout):
            result = await call(operation, payload, timeout)
            if operation == "retrieve":
                clock[0] += 23.75
            return result

        with (
            patch.object(self.backend, "call", spend),
            patch("time.monotonic", lambda: clock[0]),
            patch("depositarai.api.conversation.context.TURN_DEADLINE_S", 25),
        ):
            search = self.search(state)
        self.assertEqual(1, len(search["cards"]))
        limits = {op: seconds for op, _, seconds in self.backend.calls}
        self.assertEqual(0.25, limits["filter_suggestions"])

    def test_an_optional_failure_keeps_the_search(self):
        self.publish({"one": {"title": "Typhoons"}})
        state = {"topic": "typhoons", "publisher": formats(["研究室"])}
        call = self.backend.call

        async def unavailable(operation, payload, timeout):
            if operation == "filter_suggestions":
                raise BackendFailure("optional lookup unavailable")
            return await call(operation, payload, timeout)

        with patch.object(self.backend, "call", unavailable):
            search = self.search(state)
        self.assertEqual(1, len(search["cards"]))
        self.assertNotIn("filter_suggestions", search)

    def test_count_exceeds_the_twenty_hit_window(self):
        records = {
            f"row-{n}": {"title": "Typhoons", "resources": []}
            for n in range(21)
        }
        self.publish(records)
        state = {"topic": "typhoons", "file_access": formats(["available"])}
        search = self.search(state)
        self.assertEqual([], search["cards"])
        (suggestion,) = search["filter_suggestions"]
        self.assertEqual("file_access_include", suggestion["group"])
        self.assertEqual(21, suggestion["count"])
        self.assertEqual(["none"], suggestion["example"]["values"])
        self.assertEqual(3, len(self.requests))
        self.assertNotIn("aggs", self.requests[-1])
        self.assertFalse(any(op == "rerank" for op, *_ in self.backend.calls))
        self.requests.clear()
        search = self.search({"topic": "typhoons"})
        self.assertNotIn("filter_suggestions", search)
        self.assertEqual(2, len(self.requests))

    def test_description_only_and_no_tag_only(self):
        self.publish(
            {
                "notes": {"notes": "Water quality", "resources": []},
                "tag": {"tags": [{"name": "water"}], "resources": []},
                "other": {"title": "Waterloo", "resources": []},
            }
        )
        state = {"topic": "water", "file_access": formats(["available"])}
        (choice,) = self.search(state)["filter_suggestions"]
        self.assertEqual(
            ("file_access_include", 1), (choice["group"], choice["count"])
        )
        state["topic"] = "water quality"
        (choice,) = self.search(state)["filter_suggestions"]
        self.assertEqual(1, choice["count"])

    def test_only_main_translation_and_subject_count_once(self):
        self.publish(
            {
                "both": {"title": "水質", "notes": "Water quality"},
                "english": {"notes": "Water quality"},
                "extra": {"title": "streams"},
                "expanded": {"title": "rivers"},
            }
        )
        state = {"topic": "水質", "formats": formats(["PDF"])}
        search = self.search(
            state,
            retrieval_text={
                "query": "水質",
                "query_en": ["water quality", "streams"],
                "search_words": "rivers",
            },
        )
        (offer,) = search["filter_suggestions"]
        self.assertEqual(2, offer["count"])
        self.assertEqual("formats_include", offer["group"])

    def test_topic_only_when_both_filters_block(self):
        self.publish(
            {
                "one": {"title": "Water", "resources": []},
                "two": {"title": "Rain", "resources": []},
            }
        )
        state = {
            "topic": "water",
            "formats": formats(["CSV"]),
            "publisher": formats(["別處"]),
        }
        (offer,) = self.search(state)["filter_suggestions"]
        self.assertEqual(("all", 1), (offer["group"], offer["count"]))
        self.assertEqual("Water", offer["example"]["title"])
        self.assertEqual(3, len(self.requests))
        state["topic"] = "snow"
        self.assertEqual([], self.search(state)["filter_suggestions"])

    def test_three_double_misses_cannot_hide_the_fourth_dataset(self):
        self.publish(
            {
                **{
                    name: {"title": "Water", "resources": []} for name in "abc"
                },
                "fourth": {"title": "Water station"},
            }
        )
        state = {
            "topic": "water",
            "formats": formats(["CSV"]),
            "publisher": formats(["別處"]),
        }
        (offer,) = self.search(state)["filter_suggestions"]
        self.assertEqual("publisher_include", offer["group"])
        self.assertEqual(1, offer["count"])
        self.assertEqual("Water station", offer["example"]["title"])
        self.assertEqual(3, len(self.requests))
        self.assertEqual(
            [_record(4, "fourth")["id"]],
            self.requests[-1]["query"]["bool"]["filter"][-1]["ids"]["values"],
        )

    def test_examples_follow_topic_rank_and_require_one_proven_miss(self):
        pdf = {
            **_record(1, "one")["resources"][0],
            "format": "PDF",
            "name": "Report",
            "mimetype": "application/pdf",
        }
        years = {"start_time": "2019", "end_time": "2021"}
        self.publish(
            {
                "both": {
                    "title": "Water both",
                    "resources": [pdf],
                    **years,
                },
                "first": {
                    "title": "Water first",
                    "resources": [pdf],
                    "start_time": "2022",
                    "end_time": "2023",
                },
                "late": {"title": "Water late", **years},
                "second": {
                    "title": "Water second",
                    "resources": [pdf],
                    "start_time": "2022",
                    "end_time": "2023",
                },
            }
        )
        search = self.search(
            {
                "topic": "water",
                "formats": formats(["CSV"]),
                "time": {"start": "2022", "end": "2022"},
            }
        )
        self.assertEqual([], search["cards"])
        first, late = search["filter_suggestions"]
        self.assertEqual(
            ("formats_include", 2), (first["group"], first["count"])
        )
        self.assertEqual(("time", 1), (late["group"], late["count"]))
        example = first["example"]
        self.assertEqual("Water first", example["title"])
        self.assertEqual(_record(2, "first")["id"], example["dataset_id"])
        self.assertTrue(example["url"].endswith("/dataset/first"))
        self.assertEqual(["PDF"], example["resource_formats"])
        self.assertEqual({"id": "cc-by"}, example["licence"])
        self.assertEqual("2019", late["example"]["temporal_coverage"]["start"])
        self.assertEqual("2021", late["example"]["temporal_coverage"]["end"])
        self.assertEqual(3, len(self.requests))
        self.assertFalse(any(op == "rerank" for op, *_ in self.backend.calls))

    def test_unconfirmed_year_cannot_supply_a_format_example(self):
        self.publish(
            {
                "unknown": {"title": "Water"},
                "confirmed": {
                    "title": "Water",
                    "start_time": "2022",
                    "end_time": "2022",
                },
            }
        )
        state = {
            "topic": "water",
            "formats": formats(["PDF"]),
            "time": {"start": "2022", "end": "2022"},
        }
        (offer,) = self.search(state)["filter_suggestions"]
        self.assertEqual(1, offer["count"])
        self.assertTrue(offer["example"]["url"].endswith("/confirmed"))

    def test_unknown_year_cannot_explain_a_format_miss(self):
        self.publish({"one": {"title": "Water"}})
        state = {
            "topic": "water",
            "formats": formats(["PDF"]),
            "time": {"start": "2022", "end": "2022"},
        }
        (offer,) = self.search(state)["filter_suggestions"]
        self.assertEqual(("all", 1), (offer["group"], offer["count"]))
        self.assertEqual("Water", offer["example"]["title"])
        del state["formats"]
        self.assertEqual([], self.search(state)["filter_suggestions"])

    def test_short_list_checks_both_spellings_of_a_label(self):
        self.publish(
            {
                "one": {"title": "台北"},
                "two": {"title": "臺北", "organization": None},
            }
        )
        state = {"topic": "台北", "publisher": formats(["研究室"])}
        (offer,) = self.search(state)["filter_suggestions"]
        self.assertEqual("publisher_include", offer["group"])
        self.assertEqual(1, offer["count"])
        self.assertEqual("臺北", offer["example"]["title"])

    def test_a_shown_dataset_cannot_illustrate_an_additional_match(self):
        self.publish({"one": {"title": "Water"}})
        bundle = self.engine.search.facets.bundle
        reply = self.backend.worker.dispatch(
            "filter_suggestions",
            {
                "topic": "water",
                "translation": None,
                "conditions": {"formats": formats(["PDF"])},
                "withdrawn": [],
                "shown": list(bundle.by_id),
            },
        )
        self.assertEqual([], reply["suggestions"])

    def test_short_list_ignores_unknown_years_in_the_gain(self):
        self.publish(
            {
                "shown": {
                    "title": "Water",
                    "start_time": "2022",
                    "end_time": "2022",
                },
                "unknown": {"title": "Water"},
                "outside": {
                    "title": "Water",
                    "start_time": "2019",
                    "end_time": "2019",
                },
            }
        )
        state = {"topic": "water", "time": {"start": "2022", "end": "2022"}}
        (offer,) = self.search(state, top_k=1)["filter_suggestions"]
        self.assertEqual(("time", 1), (offer["group"], offer["count"]))
        self.assertTrue(offer["example"]["url"].endswith("/outside"))

    def test_example_lookup_reserves_half_the_remaining_budget(self):
        self.publish({"one": {"title": "Water"}})
        with (
            patch.object(CallDeadline, "remaining", return_value=8),
            patch.object(retrieval_backend, "CallDeadline") as child,
        ):
            child.return_value.run.return_value = []
            search = CallDeadline(10).run(
                self.search, {"topic": "water", "formats": formats(["PDF"])}
            )
        child.assert_called_once_with(4)
        (offer,) = search["filter_suggestions"]
        self.assertEqual(1, offer["count"])
        self.assertNotIn("example", offer)

    def test_short_lists_count_only_new_matches_across_the_catalog(self):
        self.publish(
            {
                "one": {"title": "Typhoons"},
                "two": {"title": "Typhoons"},
                "three": {"title": "Typhoons"},
                **{
                    f"row-{i}": {"title": "Typhoons", "organization": None}
                    for i in range(21)
                },
            }
        )
        state = {"topic": "typhoons", "publisher": formats(["研究室"])}
        for size in (1, 2, 3):
            self.requests.clear()
            search = self.search(state, top_k=size)
            self.assertEqual(size, len(search["cards"]))
            self.assertEqual(3, len(self.requests))
            (offer,) = search["filter_suggestions"]
            self.assertEqual(21, offer["count"])
            self.assertTrue(offer["example"]["url"].endswith("/row-0"))
            ids = self.requests[-1]["query"]["bool"]["filter"][-1]
            self.assertEqual(3, len(ids["ids"]["values"]))
            for card in search["cards"]:
                self.assertNotIn(card["dataset_id"], ids["ids"]["values"])
        self.requests.clear()
        search = self.search(
            {"topic": "typhoons", "formats": formats(exclude=["PDF"])},
            top_k=4,
        )
        self.assertEqual(4, len(search["cards"]))
        self.assertNotIn("filter_suggestions", search)
        self.assertEqual(2, len(self.requests))

    def test_only_one_side_of_a_group_can_be_removed(self):
        resource = _record(1, "a")["resources"][0]
        pdf = {
            **resource,
            "id": "pdf",
            "format": "PDF",
            "mimetype": "application/pdf",
        }
        self.publish(
            {
                "csv": {"title": "Typhoons"},
                "pdf": {"title": "Typhoons", "resources": [pdf]},
                "unrelated": {"title": "Typhoon", "notes": "Typhoons"},
            }
        )
        state = {
            "topic": "typhoons",
            "formats": formats(["CSV", "JSON"], "all", ["PDF"]),
        }
        (suggestion,) = self.search(state)["filter_suggestions"]
        self.assertEqual("formats_include", suggestion["group"])
        self.assertEqual(2, suggestion["count"])
        self.assertEqual(["CSV"], suggestion["example"]["resource_formats"])
        state["formats"] = formats(exclude=["CSV"])
        (offer,) = self.search(state)["filter_suggestions"]
        self.assertEqual(
            ("formats_exclude", 2), (offer["group"], offer["count"])
        )
        self.assertEqual(["CSV"], offer["example"]["resource_formats"])
        state["formats"] = formats(["JSON"], exclude=["PDF"])
        state["publisher"] = formats(["別處"])
        (offer,) = self.search(state)["filter_suggestions"]
        self.assertEqual(("all", 3), (offer["group"], offer["count"]))
        self.assertTrue(offer["example"]["url"].endswith("/csv"))

    def test_translated_topic_and_excluded_side(self):
        resource = _record(1, "a")["resources"][0]
        pdf = {
            **resource,
            "id": "pdf",
            "format": "PDF",
            "mimetype": "application/pdf",
        }
        self.publish(
            {
                "both": {"title": "颱風", "resources": [resource, pdf]},
                "pdf": {"title": "颱風", "resources": [pdf]},
                "csv": {"title": "Typhoons", "resources": [pdf]},
            }
        )
        state = {
            "topic": "typhoons",
            "formats": formats(["CSV"], exclude=["PDF"]),
        }
        search = self.search(
            state, retrieval_text={"query": "typhoons", "query_zh": "颱風"}
        )
        (offer,) = search["filter_suggestions"]
        self.assertEqual(
            ("formats_exclude", 1), (offer["group"], offer["count"])
        )
        self.assertTrue(offer["example"]["url"].endswith("/both"))
        self.assertEqual(5, len(self.requests))
        clauses = self.requests[-1]["query"]["bool"]["should"][0]["bool"][
            "should"
        ]
        self.assertEqual(
            ["typhoons", "颱風"],
            [clause["multi_match"]["query"] for clause in clauses],
        )

    def test_withdrawals_before_and_during_lookup(self):
        self.publish(
            {
                name: {"title": f"水質 {name}", "resources": []}
                for name in "abc"
            }
        )
        state = {"topic": "水質", "file_access": formats(["available"])}
        first, second = (_record(n, "a")["id"] for n in (1, 2))
        ids = {first}
        call = self.backend.call

        observed = []

        async def withdraw(operation, payload, timeout):
            reply = await call(operation, payload, timeout)
            if operation == "filter_suggestions":
                observed.append(
                    (payload["withdrawn"], reply["suggestions"][0]["count"])
                )
                ids.add(second)
            return reply

        with (
            patch.object(self.backend, "call", withdraw),
            patch(
                "depositarai.api.conversation.execute.search.withdrawals",
                return_value=SimpleNamespace(ids=ids),
            ),
        ):
            search = self.search(state)
        self.assertNotIn("filter_suggestions", search)
        self.assertEqual({first, second}, ids)
        self.assertEqual([([first], 2)], observed)
        self.assertEqual(
            [_record(n, "a")["id"] for n in (2, 3)],
            self.requests[-1]["query"]["bool"]["filter"][-1]["ids"]["values"],
        )
