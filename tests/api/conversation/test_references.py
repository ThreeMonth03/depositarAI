"""Resolve file names against the current catalog across turns."""

import asyncio
from contextlib import nullcontext
from dataclasses import replace
from types import MappingProxyType, SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote
from uuid import UUID, uuid4

from depositarai.api.conversation import (
    catalog_records,
    references,
)
from depositarai.api.conversation.execute.resources import link_resources
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.types import SearchState, TurnRequest
from depositarai.api.shared.admission import FairQueue
from depositarai.api.shared.catalog import clear, lookups, public_keys
from depositarai.api.shared.catalog_limits import MAX_PUBLIC_KEYS
from depositarai.catalog.errors import BundleError
from depositarai.eligibility import EligibilityError
from tests.api.retrieval.fixtures.choices import (
    SealedSearch,
)
from tests.api.retrieval.fixtures.search import ids
from tests.support.dataset_fixtures import (
    formats,
    in_memory,
)


class FileReferenceTests(SealedSearch):
    def setUp(self):
        super().setUp()
        self.addCleanup(clear)
        self.runner = self.enterContext(asyncio.Runner())
        self.filename = "Tide_gauge_2019_v2.csv"
        self.chinese = "施工檢查表_112年7月.pdf"
        names = [
            [
                "shared.csv",
                "shared.csv",
                "unknown.abc",
                "folder/a.csv",
                r"folder\b.csv",
                ".csv",
                "rain.2025.csv",
            ],
            [self.filename, "SHARED.CSV", "臺南.csv", "pair.csv"],
            [self.chinese, "shared.csv", "pair.csv", "rain.2024.csv"],
            [],
        ]
        self.publish(
            {
                f"station-{n}": {
                    "title": self.filename if n == 0 else f"Station {n}",
                    "resources": [
                        {"name": name, "format": "CSV"}
                        for name in [*files, "common.csv"]
                    ],
                }
                for n, files in enumerate(names)
            }
        )
        self.owners = list(self.engine.search.facets.bundle.by_id)
        public_keys(self.settings)

    def reference(self, query):
        return self.runner.run(references.reference(self.settings, query))

    def upload(self, segment, label="潮位觀測"):
        resource_id = str(uuid4())
        return {
            "name": label,
            "format": "CSV",
            "id": resource_id,
            "url_type": "upload",
            "url": f"https://example.test/resource/{resource_id}/download/"
            + segment,
        }

    def test_the_latest_csv_is_the_one_that_the_card_calls_csv(self):
        files = [
            self.upload("shore.csv", "shore_v20251203"),
            # The publisher calls this PDF a CSV file, too.
            self.upload("shore.pdf", "shore_v20260108")
            | {"mimetype": "application/pdf"},
            self.upload("notes", "shore_v20260201") | {"format": ""},
        ]
        self.publish({"east": {"title": "沿岸植物清冊", "resources": files}})
        self.backend.plan = {
            "kind": "new_search",
            "topic": "沿岸植物清冊",
            "roles": {"最新": "include", "CSV": "include"},
        }
        reply = self.runner.run(
            self.engine.turn(
                TurnRequest(query="沿岸植物清冊的最新版想拿 CSV 檔"), "test"
            )
        )
        [card] = reply.search.cards
        [link] = card.matched_resources
        self.assertEqual("shore_v20251203", link.name)
        self.assertEqual(link.url, reply.version_resource.url)

    def test_stored_names_need_one_letter(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        names = ("tide2019.csv", "H29.pdf", "水.csv")
        self.publish({"east": {"resources": [self.upload(n) for n in names]}})
        for name in names:
            self.assertEqual((self.owners[0],), self.reference(name))

    def test_duplicate_uploads_keep_three_linkable_labels(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        files = [
            self.upload("report.pdf", str(y)) | {"id": str(UUID(int=y))}
            for y in range(2021, 2025)
        ]
        invalid = self.upload("report.pdf") | {"id": ""}
        self.publish({"east": {"resources": [invalid, *files]}})
        card = SimpleNamespace(
            dataset_id=self.owners[0],
            url=self.engine.search.facets.bundle.documents[0]["url"],
            resource_context=[],
        )
        catalog_records.link_stored_files(self.settings, [card], "report.pdf")
        self.assertEqual(
            [
                (f["name"], card.url + "/resource/" + f["id"])
                for f in files[:3]
            ],
            [(link.name, link.url) for link in card.matched_resources],
        )

    def test_a_download_link_uses_the_format_of_its_card(self):
        file = self.upload("shore.pdf") | {"mimetype": "application/pdf"}
        other = self.upload("tide.csv", "Water levels")
        self.publish({"east": {"resources": [file, other]}})
        [document] = self.engine.search.facets.bundle.documents
        card = SimpleNamespace(
            dataset_id=document["dataset_id"],
            url=document["url"],
            resource_context=[],
        )
        catalog_records.link_stored_files(self.settings, [card], "shore.pdf")
        [link] = card.matched_resources
        self.assertEqual({"CSV", "PDF"}, set(document["resource_formats"]))
        self.assertEqual("PDF", link.format)

    def test_a_download_lookup_refuses_incomplete_format_evidence(self):
        clear()
        bundle = self.engine.search.facets.bundle
        key = self.owners[0]
        facts = bundle.condition_metadata[key]
        incomplete = {**facts, "resource_evidence": ()}
        broken = replace(
            bundle,
            condition_metadata={**bundle.condition_metadata, key: incomplete},
        )
        with (
            patch(
                "depositarai.api.shared.catalog.sealed_bundle",
                return_value=broken,
            ),
            self.assertRaises(ValueError),
        ):
            lookups(self.settings)

    def test_download_name_updates_only_the_matching_preview(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        file = self.upload("Tide%25202021%252Ecsv", "")
        self.publish({"east": {"resources": [file]}})
        query = "Tide%202021%2Ecsv"
        self.assertEqual((self.owners[0],), self.reference(query))
        url = self.engine.search.facets.bundle.documents[0]["url"]
        preview = SimpleNamespace(name="", url=url + "/resource/" + file["id"])
        card = SimpleNamespace(
            dataset_id=self.owners[0],
            url=url,
            resource_context=[preview],
        )
        catalog_records.link_stored_files(self.settings, [card], query)
        self.assertEqual("Tide 2021.csv", card.matched_resources[0].name)
        self.assertEqual("Tide 2021.csv", preview.name)

    def test_a_stored_match_or_a_failed_lookup_stops_the_format_lookup(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        request = TurnRequest(query="tide.csv")
        planned = SimpleNamespace(
            state=SearchState(topic="tide", formats=formats(["CSV"])),
            exact_ids=self.owners[:1],
            count_selection=None,
        )
        search = SimpleNamespace(
            cards=[SimpleNamespace(dataset_id=self.owners[0])]
        )
        with patch.object(catalog_records, "resource_links") as links:
            for result in (True, BundleError("missing"), OSError("stopped")):
                failed = result is not True
                with (
                    self.subTest(result=result),
                    patch.object(
                        catalog_records,
                        "link_stored_files",
                        side_effect=[result],
                    ),
                    self.assertRaises(EligibilityError)
                    if failed
                    else nullcontext(),
                ):
                    linked = self.runner.run(
                        link_resources(self.settings, request, search, planned)
                    )
                    self.assertIs(search, linked)
                links.assert_not_called()

    def test_stored_name_links_the_matching_file_on_each_card(self):
        query = "Tide_Levels.csv"
        resource = self.upload("tide%255Flevels.csv?day=1#view")
        other = self.upload("tide_levels.csv", "")
        self.publish(
            {"east": {"resources": [resource]}, "west": {"resources": [other]}}
        )
        owners = list(self.engine.search.facets.bundle.by_id)
        files = dict(zip(owners, (resource["id"], other["id"]), strict=True))
        self.assertEqual(tuple(owners), self.reference(f"「{query}」"))
        self.assertEqual((), self.reference("find " + query))
        reply = self.runner.run(
            self.engine.turn(TurnRequest(query=query), "test")
        )
        self.assertCountEqual(owners, ids(reply)[:2])
        for card in reply.search.cards[:2]:
            (link,) = card.matched_resources
            self.assertEqual(query, link.name)
            self.assertEqual(
                card.url + "/resource/" + files[card.dataset_id], link.url
            )
        with patch.object(
            references,
            "withdrawals",
            return_value=SimpleNamespace(ids={owners[0]}),
        ):
            self.assertEqual((owners[1],), self.reference(query))
        self.publish(
            {"east": {"resources": [resource | {"state": "deleted"}]}}
        )
        self.assertEqual((), self.reference(query))

    def test_stored_name_survives_repeat_and_count(self):
        query = "River Levels.csv"
        resource = self.upload("River%2520Levels.csv")
        self.publish({"east": {"resources": [resource]}})
        page = self.runner.run(
            self.engine.turn(TurnRequest(query=query), "first")
        )
        self.assertEqual(self.owners[:1], ids(page))
        repeat = ConditionEditRequest(
            state=page.state,
            edit={"op": "repeat"},
            previous_message=query,
            previous_dataset_ids=ids(page),
        )
        self.backend.plan = {"kind": "count"}
        count = self.runner.run(
            self.engine.turn(
                TurnRequest(query="How many of these?", state=page.state),
                "count",
            )
        )
        self.assertTrue(count.count_selection.reference)
        opening = repeat.model_copy(
            update={
                "count_selection": count.count_selection,
                "previous_message": None,
            }
        )
        for result in (
            page,
            count,
            self.runner.run(self.engine.turn(repeat, "repeat")),
            self.runner.run(self.engine.turn(opening, "open")),
        ):
            (card,) = result.search.cards
            (link,) = card.matched_resources
            self.assertEqual(query, link.name)
            self.assertEqual(
                card.url + "/resource/" + resource["id"], link.url
            )

    def test_a_format_filter_cannot_replace_the_named_file(self):
        named = self.upload("levels.csv")
        files = [self.upload("rain.csv", "Rain level readings"), named]
        self.publish({"east": {"resources": files}})
        request = ConditionEditRequest(
            state=SearchState(topic="Levels.csv", formats=formats(["CSV"])),
            edit={"op": "repeat"},
            previous_message="Levels.csv",
            previous_dataset_ids=self.owners[:1],
        )
        reply = self.runner.run(self.engine.turn(request, "test"))
        (card,) = reply.search.cards
        self.assertEqual(
            [("Levels.csv", card.url + "/resource/" + named["id"])],
            [(link.name, link.url) for link in card.matched_resources],
        )

    def test_only_uploads_supply_stored_names(self):
        external = self.upload("river.csv") | {
            "url_type": "link",
            "file_name": "gauge.csv",
        }
        self.publish(
            {"east": {"resources": [external, self.upload("tide.csv")]}}
        )
        self.assertEqual((), self.reference("river.csv"))
        self.assertEqual((), self.reference("gauge.csv"))
        self.assertEqual((self.owners[0],), self.reference("tide.csv"))

    def test_stored_names_respect_label_keys_and_the_owner_limit(self):
        self.publish(
            {
                f"station-{n}": {
                    "resources": [
                        self.upload("gauge.csv", "common.csv"),
                        self.upload("common.csv"),
                        self.upload("station.csv"),
                    ]
                    + ([{"name": "station.csv"}] if n == 0 else [])
                }
                for n in range(MAX_PUBLIC_KEYS + 1)
            }
        )
        self.assertEqual((), self.reference("common.csv"))
        self.assertEqual((), self.reference("gauge.csv"))
        self.assertEqual((self.owners[0],), self.reference("station.csv"))
        self.publish(
            {
                f"station-{n}": {
                    "resources": [
                        self.upload("report.pdf"),
                        self.upload("report.pdf", "備註"),
                    ]
                }
                for n in range(MAX_PUBLIC_KEYS)
            }
        )
        self.assertEqual(
            tuple(self.owners[:MAX_PUBLIC_KEYS]), self.reference("report.pdf")
        )

    def test_at_most_five_decodings(self):
        name = "水位觀測.csv"
        segment = name
        for _ in range(5):
            segment = quote(segment)
        self.publish({"east": {"resources": [self.upload(segment)]}})
        self.assertEqual((self.owners[0],), self.reference(name))
        self.publish({"east": {"resources": [self.upload(quote(segment))]}})
        self.assertEqual((), self.reference(name))
        self.assertEqual((), self.reference(quote(name)))

    def test_generic_and_unsafe_stored_names_do_not_resolve(self):
        long_name = "water" + "x" * 91 + ".csv"
        names = (
            "data.csv",
            "的.csv",
            "%22river.csv%22",
            "tide%200900000000.csv",
            "download.csv",
            "123.csv",
            "a0000000-0000-4000-8000-000000000011.csv",
            "https%3A%2F%2Fexample.test%2Fwater.csv",
            "water%252Flevel.csv",
            "water%FF.csv",
            "water%ZZ.csv",
            "water%3Flevel.csv",
            "water%23level.csv",
            "water%3Alevel.csv",
            "water%25level.csv",
            "water%E2%80%AElevel.csv",
            long_name,
            "tide%252Ecsv%25E",
            "tide.csv%",
        )
        self.publish(
            {"east": {"resources": [self.upload(name) for name in names]}}
        )
        self.assertEqual({}, lookups(self.settings).files)
        self.publish(
            {
                "east": {
                    "resources": [
                        self.upload("river.csv") | {"format": "CSV@other"},
                    ]
                }
            }
        )
        self.assertEqual({}, lookups(self.settings).files)

    def test_filename_wins_over_title_without_interpreting_dates(self):
        for query, owner in (
            (self.filename, self.owners[1]),
            ('  "TIDE_GAUGE_2019_V2.CSV"  ', self.owners[1]),
            (f"「{self.chinese}」", self.owners[2]),
            ("台南．ＣＳＶ", self.owners[1]),
        ):
            with self.subTest(query):
                self.backend.calls.clear()
                reply = self.runner.run(
                    self.engine.turn(TurnRequest(query=query), "test")
                )
                self.assertEqual("ok", reply.status)
                self.assertEqual(owner, ids(reply)[0])
                self.assertIsNone(reply.state.time)
                self.assertIsNone(reply.state.formats)
                self.assertNotIn(
                    "conversation_plan", [op for op, *_ in self.backend.calls]
                )

    def test_count_follows_a_filename_to_its_new_owner(self):
        self.backend.plan = {"kind": "count"}
        question = TurnRequest(
            query="How many of these are there?",
            state=SearchState(topic=self.filename),
        )
        count = self.runner.run(self.engine.turn(question, "count"))
        self.assertIn("1 dataset matches", count.followup_notice)
        selection = count.count_selection
        self.assertTrue(selection.reference)
        self.assertIn(self.filename, selection.basis)
        self.assertEqual([self.owners[1]], ids(count))
        self.assertIn("dataset reference", count.followup_notice)
        follow_up = TurnRequest(
            query="How many of these?",
            state=count.state,
            previous_count=selection,
        )
        opening = ConditionEditRequest(
            state=question.state,
            edit={"op": "restore", "state": selection.scope},
            count_selection=selection,
        )
        self.publish(
            {
                "station-0": {
                    "resources": [{"name": self.filename, "format": "CSV"}],
                },
                "station-1": {},
            }
        )
        page = self.runner.run(self.engine.turn(opening, "page"))
        self.assertEqual([self.owners[0]], ids(page))
        self.assertEqual(count.followup_notice, page.followup_notice)
        self.backend.plan = {"kind": "count"}
        later = self.runner.run(self.engine.turn(follow_up, "later"))
        self.assertEqual([self.owners[0]], ids(later))

        self.publish({"station-0": {}, "station-1": {}})
        self.backend.plan = {"kind": "count"}
        lost = self.runner.run(self.engine.turn(follow_up, "lost"))
        self.assertEqual("unavailable", lost.status)
        self.assertIsNone(lost.search)
        missing = self.runner.run(self.engine.turn(opening, "missing"))
        self.assertIsNone(missing.search)
        self.assertEqual("clarification_required", missing.status)
        self.assertIn("no longer in the catalog", missing.message)
        chinese = selection.model_copy(update={"lang": 0})
        retry = opening.model_copy(update={"count_selection": chinese})
        missing = self.runner.run(self.engine.turn(retry, "missing"))
        self.assertIsNone(missing.search)
        self.assertIn("目錄裡已經沒有", missing.message)

    def test_load_more_keeps_filename_owners_ahead_of_titles(self):
        for query, owners in (
            (self.filename, self.owners[1:2]),
            ("pair.csv", self.owners[1:3]),
        ):
            with self.subTest(query=query):
                first = self.runner.run(
                    self.engine.turn(TurnRequest(query=query, top_k=1), "one")
                )
                self.assertIn(ids(first)[0], owners)
                more = self.runner.run(
                    self.engine.turn(
                        ConditionEditRequest(
                            edit={"op": "repeat"},
                            state=first.state,
                            retrieval_text=first.retrieval_text,
                            previous_message=query,
                            previous_dataset_ids=ids(first),
                            top_k=4,
                        ),
                        "more",
                    )
                )
                self.assertCountEqual(owners, ids(more)[: len(owners)])

    def test_a_file_reference_keeps_its_filters_without_removal_advice(self):
        request = ConditionEditRequest(
            state=SearchState(topic=self.filename, formats=formats(["PDF"])),
            edit={"op": "repeat"},
            previous_message=self.filename,
            previous_dataset_ids=[self.owners[1]],
        )
        reply = self.runner.run(self.engine.turn(request, "test"))
        self.assertEqual([], ids(reply))
        self.assertFalse(reply.search.filter_suggestions)

    def test_two_owners_lead_the_same_reply(self):
        reply = self.runner.run(
            self.engine.turn(TurnRequest(query="pair.csv"), "test")
        )
        self.assertEqual("ok", reply.status)
        self.assertCountEqual(self.owners[1:3], ids(reply)[:2])

    def test_shared_names_count_distinct_owners_before_withdrawals(self):
        self.assertNotIn("common.csv", lookups(self.settings).files)
        self.assertEqual(
            tuple(self.owners[:MAX_PUBLIC_KEYS]), self.reference("shared.csv")
        )
        self.assertEqual((), self.reference("common.csv"))
        with patch.object(
            references,
            "withdrawals",
            return_value=SimpleNamespace(ids={self.owners[1]}),
        ):
            self.assertEqual((), self.reference(self.filename))
            self.assertEqual((), self.reference(self.owners[1]))
            self.assertEqual(
                (self.owners[0], self.owners[2]), self.reference("shared.csv")
            )
            self.assertEqual((), self.reference("common.csv"))

    def test_a_fifth_owner_cannot_revive_an_overflowed_filename(self):
        self.publish(
            {
                f"station-{n}": {
                    "resources": [{"name": "common.csv", "format": "CSV"}]
                }
                for n in range(MAX_PUBLIC_KEYS + 2)
            }
        )
        self.assertEqual((), self.reference("common.csv"))

    def test_only_the_whole_known_name_resolves(self):
        for query in (
            "find " + self.filename,
            self.filename + " please",
            f"「{self.chinese}」 資料",
            "unknown.abc",
            "folder/a.csv",
            r"folder\b.csv",
            ".csv",
            "a.csv",
            "missing.csv",
            "station-0",
        ):
            with self.subTest(query):
                self.assertEqual((), self.reference(query))

    def test_only_the_complete_base_name_identifies_the_owner(self):
        self.assertEqual(
            (self.owners[0],), self.reference('" rain.2025.csv "')
        )
        self.assertEqual((self.owners[2],), self.reference("rain.2024.csv"))
        self.assertEqual((), self.reference("rain.2025.pdf"))
        index = lookups(self.settings)
        self.assertIs(index, lookups(self.settings))
        self.assertIs(index.keys, public_keys(self.settings))
        self.assertIsInstance(index.files, MappingProxyType)

    def test_a_failed_read_cannot_become_another_search(self):
        repeat = ConditionEditRequest(
            state=SearchState(topic=self.filename),
            edit={"op": "repeat"},
            previous_message=self.filename,
            previous_dataset_ids=self.owners[1:2],
        )
        for request in (TurnRequest(query=self.filename), repeat):
            with patch.object(references, "lookups", side_effect=OSError):
                failed = self.runner.run(self.engine.turn(request, "failed"))
            self.assertEqual("unavailable", failed.status)
            self.assertIsNone(failed.search)
            retry = self.runner.run(self.engine.turn(request, "retry"))
            self.assertEqual(self.owners[1], ids(retry)[0])

    def test_a_failed_read_cannot_say_a_reference_is_gone(self):
        self.backend.plan = {"kind": "count"}
        for topic in (self.filename, self.owners[1]):
            state = SearchState(topic=topic)
            question = TurnRequest(query="How many of these?", state=state)
            for name in ("lookups", "withdrawals"):
                with patch.object(references, name, side_effect=OSError):
                    reply = self.runner.run(self.engine.turn(question, "no"))
                self.assertEqual("unavailable", reply.status)
                self.assertIsNone(reply.count_selection)
            count = self.runner.run(self.engine.turn(question, "count"))
            selection = count.count_selection
            self.assertTrue(selection.reference)
            opening = ConditionEditRequest(
                state=state,
                edit={"op": "restore", "state": selection.scope},
                count_selection=selection,
            )
            for name, error in (
                ("lookups", BundleError),
                ("withdrawals", EligibilityError),
                ("withdrawals", OSError),
            ):
                with (
                    self.subTest(topic=topic, name=name, error=error),
                    patch.object(references, name, side_effect=error),
                ):
                    reply = self.runner.run(self.engine.turn(opening, "page"))
                    self.assertEqual("unavailable", reply.status)
                    self.assertIsNone(reply.search)

    def test_a_failed_read_cannot_reveal_file_owners(self):
        for name, error in (
            ("lookups", BundleError),
            ("withdrawals", EligibilityError),
            ("withdrawals", OSError),
        ):
            with (
                self.subTest(name=name, error=error),
                patch.object(references, name, side_effect=error),
                self.assertRaises(EligibilityError),
            ):
                self.reference(self.filename)
        with (
            patch.object(references, "lookups", side_effect=TypeError),
            self.assertRaises(TypeError),
        ):
            self.reference(self.filename)

    def test_a_repeat_resolves_only_current_owners(self):
        def repeat():
            return self.runner.run(
                references.looked_up(
                    self.settings, "pair.csv", self.owners[1:3]
                )
            )

        self.assertEqual(self.owners[1:3], repeat())
        with patch.object(
            references,
            "withdrawals",
            return_value=SimpleNamespace(ids={self.owners[1]}),
        ):
            self.assertEqual([self.owners[2]], repeat())

    def test_count_opens_only_the_file_owners_even_with_a_title_match(self):
        self.backend.plan = {"kind": "count"}
        state = SearchState(topic=self.filename)
        question = TurnRequest(query="How many of these?", state=state)
        count = self.runner.run(self.engine.turn(question, "count"))
        self.assertNotIn(
            "conversation_translate", [op for op, *_ in self.backend.calls]
        )
        page = self.runner.run(
            self.engine.turn(
                ConditionEditRequest(
                    state=state,
                    edit={"op": "repeat"},
                    count_selection=count.count_selection,
                ),
                "page",
            )
        )
        self.assertEqual([self.owners[1]], ids(page))
        self.assertEqual(count.followup_notice, page.followup_notice)

    def test_full_queue_still_searches_plainly(self):
        self.engine.slots = FairQueue(waiting=0)

        async def search():
            async with self.engine.slots.claim("holder"):
                return await self.engine.turn(
                    TurnRequest(query=self.filename), "test", "guest"
                )

        reply = self.runner.run(search())
        self.assertEqual("degraded", reply.status)
        self.assertEqual(self.filename, reply.state.topic)
        self.assertEqual(
            ["scope", "retrieve"], [op for op, *_ in self.backend.calls]
        )
        self.assertNotIn("exact_ids", self.backend.calls[-1][1])
