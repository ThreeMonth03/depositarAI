"""Search a sealed catalog by a choice, with the retrieval code itself.

Only the models and the index server are replaced. The stand-in for the
server applies the filters of a request, as OpenSearch does, and no more.
"""

import json
from dataclasses import replace
from unittest.mock import patch

from depositarai.api.retrieval import index
from depositarai.api.retrieval.retrieval_backend import run
from depositarai.catalog import steps
from depositarai.catalog.build import identity
from depositarai.catalog.choices import CKAN_CHOICES
from depositarai.catalog.index_name import catalog_index
from depositarai.catalog.resources import publisher_url
from depositarai.conditions import index_fields
from tests.support.conversation_http import ConversationHTTPCase
from tests.support.dataset_fixtures import ConversationFixture, formats
from tests.support.sealed_catalog_fixture import (
    SealedCatalogFixture,
    _record,
    evaluate,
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


class IndexServer(index.IndexClient):
    def __init__(self, bundle, excluded):
        self.bundle, self.excluded = bundle, excluded
        self.binding = {"index": catalog_index(bundle.bundle_id)}
        self.by_id = {row["dataset_id"]: row for row in bundle.documents}

    def embed(self, queries):
        return [[0.1] * 768 for _ in queries]

    def _search(self, body):
        outer = body["query"]["bool"]
        filters = [*outer["filter"]]
        if vector := outer["must"][0].get("nested"):
            knn = vector["query"]["knn"][index_fields.VECTOR_FIELD]
            filters.append(knn["filter"])
        hits = []
        for key, row in self.by_id.items():
            metadata = self.bundle.condition_metadata[key]
            fields = index_fields.metadata(metadata, self.bundle.bundle_id)
            source = json.loads(json.dumps(dict(row), default=list))
            flat = {f"{index_fields.FIELD}.{k}": v for k, v in fields.items()}
            flat |= {**source, "_id": key}
            if all(evaluate(query, flat) for query in filters):
                source[index_fields.FIELD] = fields
                hit = {"_index": self.binding["index"], "_source": source}
                hits.append(hit | {"_score": 1.0})
        return {
            "timed_out": False,
            "_shards": {"total": 1, "successful": 1, "failed": 0},
            "hits": {"hits": hits[: body["size"]]},
        }


class RealRetrieval(ConversationFixture):
    def __init__(self, settings):
        super().__init__()
        self.settings = settings

    async def call(self, operation, payload, timeout):
        if operation in {"retrieve", "condition_states"}:
            return run(operation, payload, self.settings)
        return await super().call(operation, payload, timeout)


class ChoiceSearchTests(ConversationHTTPCase):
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
        self.enterContext(patch.object(index, "IndexClient", IndexServer))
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
            ("CC BY 的水質資料", {}, "by"),
            ("CC BY 或 CC0 的水質資料", {}, "by", "zero"),
            ("可以商用的水質資料", {}, "by", "taiwan", "zero"),
            # The narrower of the two decides.
            ("可以商用的 CC BY 水質資料", {}, "by"),
            ("只要可以商用的 CC BY 水質資料", {}, "by"),
            ("non-commercial CC BY-NC-SA water data", {}, "by-nc-sa"),
            # Nobody publishes under GFDL here, so it decides nothing.
            ("可以商用的 GFDL 水質資料", {}, "by", "taiwan", "zero"),
            (
                "water data for non-commercial use",
                {},
                *("by", "by-nc-sa", "taiwan", "zero"),
            ),
            (
                # A question can't leave out a licence. A notice says so.
                "可以商用的水質資料，但不要 CC BY",
                {"CC BY": "exclude"},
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
        linked = {**entry, "url": "https://depositarai.test/a.csv"}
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
                self.assertEqual(({"linked"}, set()), self.found(query))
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
