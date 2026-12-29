import tempfile
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from depositarai import eligibility
from depositarai.api.conversation import catalog_records
from depositarai.api.conversation.engine import ConversationEngine
from depositarai.api.conversation.wire.condition_edits import (
    ConditionEditRequest,
)
from depositarai.api.conversation.wire.turn_replies import TurnResponse
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.dates import Interval
from tests.support.dataset_fixtures import (
    IDS,
    PLAN,
    browse_bundle,
    evidence_document,
    formats,
    in_memory,
)
from tests.support.dataset_fixtures import resource as format_evidence

from .fixtures.records import SETTINGS, CatalogRecordFixture, resource


class ResourceLinkTests(CatalogRecordFixture):
    async def test_search_targets_verified_resources_without_an_answer_call(
        self,
    ):
        self.backend.plan = {
            **PLAN,
            "topic": "河口監測",
            "roles": {"CSV": "include"},
        }
        request = TurnRequest(query="找河口監測的測站點位 CSV")
        reply = await self.engine.turn(request, "test")
        self.assertEqual("ok", reply.status)
        matched = [
            link
            for card in reply.search.cards
            for link in card.matched_resources
        ]
        self.assertEqual(["測站點位"], [link.name for link in matched])
        more = ConditionEditRequest(
            edit={"op": "repeat"},
            state=reply.state,
            retrieval_text=reply.retrieval_text,
            previous_message=request.query,
        )
        longer = await self.engine.turn(more, "test")
        self.assertEqual(reply.search.cards, longer.search.cards)
        self.assertNotIn(
            "conversation_catalog_answer",
            [op for op, *_ in self.backend.calls],
        )

    async def test_fourth_csv_matches_the_year_kept_on_repeat(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        topic = "groundwater levels"
        names = [
            f"groundwater_levels_{year}.csv" for year in range(2019, 2023)
        ]
        self.docs[0].update(title=topic, resource_count=4)
        self.metadata[IDS[0]]["resources"] = [
            resource(i, name, "CSV") for i, name in enumerate(names, 2)
        ]
        self.bundle.condition_metadata[IDS[0]] = evidence_document(
            *(format_evidence(declared="CSV") for _ in names),
            start="2019",
            end="2022",
        )
        self.backend.plan = {
            **PLAN,
            "topic": topic,
            "roles": {"CSV": "include", "2022": "include"},
        }
        first = await self.engine.turn(
            TurnRequest(query="groundwater levels 2022 CSV"), "test"
        )
        self.assertEqual("2022", first.state.time.start)
        self.assertEqual(names[-1], self.link_names(first)[0])
        repeat = ConditionEditRequest(
            edit={"op": "repeat"},
            state=first.state,
            retrieval_text=first.retrieval_text,
            previous_message="groundwater levels CSV",
        )
        again = await self.engine.turn(repeat, "test")
        self.assertEqual(names[-1], self.link_names(again)[0])

    async def test_file_year_breaks_ties_after_topic_and_format(self):
        self.enterContext(patch("asyncio.to_thread", in_memory))
        request = self.csv_browse()
        names = ["tide 2019", "level 2019", "level 2020", "level"]
        files = [resource(i, name, "CSV") for i, name in enumerate(names, 1)]
        files[-1].update(file_name="2019-2023.csv")
        files.append(resource(5, "level 2022", "PDF"))
        self.metadata[IDS[2]]["resources"] = files
        self.sealed.return_value.condition_metadata[IDS[2]] = (
            evidence_document(
                *(format_evidence(declared=row["format"]) for row in files),
                start="2019",
                end="2025",
            )
        )
        for period, expected in (
            (None, names[:3]),
            (Interval(start="2025", end="2025"), names[:3]),
            (Interval(start="2019", end="2020"), names[:3]),
            (
                Interval(start="2022", end="2022"),
                [names[0], names[3], names[1]],
            ),
        ):
            with self.subTest(period=period):
                repeat = request.model_copy(
                    update={
                        "state": request.state.updated({"time": period}),
                        "previous_message": "tide CSV",
                    }
                )
                reply = await self.engine.turn(repeat, "test")
                self.assertEqual(expected, self.link_names(reply))

    async def test_csv_links_survive_a_year_change_and_load_more(self):
        self.backend.plan = {
            **PLAN,
            "topic": "河口監測",
            "roles": {"CSV": "include"},
        }
        first = await self.engine.turn(
            TurnRequest(query="河口監測 CSV"), "test"
        )
        self.backend.plan = {"kind": "refine", "roles": {"1": "include"}}
        for query in ("2024 only", "只要 2024 年"):
            with self.subTest(query):
                reply = await self.engine.turn(
                    TurnRequest(query=query, state=first.state), "test"
                )
                self.assertEqual(["CSV"], reply.state.formats.include)
                self.assertEqual("2024", reply.state.time.start)
                more = ConditionEditRequest(
                    edit={"op": "repeat"},
                    state=reply.state,
                    retrieval_text=reply.retrieval_text,
                    previous_message=query,
                )
                longer = await self.engine.turn(more, "test")
                for page in (reply, longer):
                    self.assertEqual(["測站點位"], self.link_names(page))

    @staticmethod
    def link_names(reply: TurnResponse):
        assert reply.search is not None
        return [
            link.name
            for card in reply.search.cards
            for link in card.matched_resources
        ]

    async def test_a_filter_without_a_message_ranks_files_by_topic(self):
        files = self.resources[IDS[0]]
        files.insert(0, resource(1, "鳥類", "CSV"))
        evidence = self.bundle.condition_metadata[IDS[0]]["resource_evidence"]
        evidence.insert(0, format_evidence(files[0]["url"], "CSV"))
        request = ConditionEditRequest(
            edit={
                "op": "add",
                "value": {
                    "group": "formats_include",
                    "values": ["CSV"],
                    "mode": "any",
                },
            },
            state={"topic": "測站點位"},
        )
        reply = await self.engine.turn(request, "test")
        self.assertEqual(["測站點位", "鳥類"], self.link_names(reply))

    async def test_each_card_links_its_own_files(self):
        birds = self.resources[IDS[1]]
        birds.append(resource(3, "鳥類清單", "CSV"))
        self.bundle.condition_metadata[IDS[1]]["resource_evidence"].append(
            format_evidence(birds[-1]["url"], "CSV")
        )
        request = ConditionEditRequest(
            edit={"op": "repeat"},
            state={"topic": "河口", "formats": formats(["CSV"])},
        )
        links = {IDS[0]: ["測站點位"], IDS[1]: ["鳥類清單"]}
        # A dataset can be withdrawn while the search runs.
        for withdrawn in ((), IDS[1:2]):
            listed = SimpleNamespace(ids=frozenset(withdrawn))
            with (
                self.subTest(withdrawn=withdrawn),
                patch.object(
                    catalog_records, "withdrawals", return_value=listed
                ),
            ):
                reply = await self.engine.turn(request, "test")
                self.assertEqual(
                    {k: v for k, v in links.items() if k not in withdrawn},
                    {
                        card.dataset_id: [
                            link.name for link in card.matched_resources
                        ]
                        for card in reply.search.cards
                        if card.matched_resources
                    },
                )

    async def test_filter_row_links_only_an_included_format(self):
        for value, expected in (
            (
                {"group": "formats_include", "values": ["CSV"], "mode": "any"},
                ["測站點位"],
            ),
            ({"group": "formats_exclude", "values": ["CSV"]}, []),
        ):
            with self.subTest(value):
                request = ConditionEditRequest(
                    edit={"op": "add", "value": value},
                    state={"topic": "河口監測"},
                )
                reply = await self.engine.turn(request, "test")
                self.assertEqual("ok", reply.status)
                self.assertEqual(expected, self.link_names(reply))

    def csv_browse(self):
        bundle = self.sealed.return_value = browse_bundle()
        self.start_patch(
            "depositarai.api.conversation.execute.periods.sealed_bundle"
        ).return_value = bundle
        self.metadata[IDS[2]] = {
            "resources": [resource(3, "潮位", "CSV")],
        }
        bundle.condition_metadata[IDS[2]] = evidence_document(
            format_evidence(declared="CSV")
        )
        return ConditionEditRequest(
            edit={"op": "repeat"},
            state={"browse": True, "formats": formats(["CSV"])},
        )

    async def test_browsing_by_format_links_the_matching_file(self):
        request = self.csv_browse()
        reply = await self.engine.turn(request, "test")
        (card,) = reply.search.cards
        self.assertEqual(
            ["潮位"], [link.name for link in card.matched_resources]
        )

    async def test_withdrawal_during_link_lookup_fails_the_search(self):
        browse = self.csv_browse()
        ranked = ConditionEditRequest(
            edit={"op": "repeat"},
            state={"topic": "河口監測", "formats": formats(["CSV"])},
        )
        for request, key in ((browse, IDS[2]), (ranked, IDS[1])):
            with self.subTest(key=key):
                if request is ranked:
                    self.sealed.return_value = self.bundle
                entry = {
                    "evidence": "manual",
                    "observed_at": "2026-01-01T00:00:00Z",
                }
                await self.check_link_race(
                    request,
                    key,
                    eligibility.encode(2, {key: entry}),
                    after_lookup=False,
                )

    async def test_unreadable_withdrawals_after_link_lookup_fail_search(self):
        await self.check_link_race(
            self.csv_browse(), IDS[2], b"invalid", after_lookup=True
        )

    async def check_link_race(
        self,
        request: ConditionEditRequest,
        key: str,
        replacement: bytes,
        *,
        after_lookup: bool,
    ):
        lookup = catalog_records.resource_links
        with tempfile.TemporaryDirectory() as root:
            settings = replace(SETTINGS, eligibility_root=Path(root))
            service = ConversationEngine(settings, self.backend)
            path = Path(root) / eligibility.FILE_NAME
            path.write_bytes(eligibility.encode(1, {}))
            first = await service.turn(request, "test")
            self.assertEqual("ok", first.status)
            self.assertIn(
                key, [card.dataset_id for card in first.search.cards]
            )

            def change_list(*args: Any):
                if not after_lookup:
                    path.write_bytes(replacement)
                links = lookup(*args)
                if after_lookup:
                    path.write_bytes(replacement)
                return links

            with patch.object(catalog_records, "resource_links", change_list):
                reply = await service.turn(request, "test")
            self.assertEqual("unavailable", reply.status)
            self.assertIsNone(reply.search)

    async def test_csv_links_follow_evidence_on_browse_and_year_edit(self):
        request = self.csv_browse()
        wrong = "https://example.test/wrong.pdf"
        right = "https://example.test/right.csv"
        self.metadata[IDS[2]]["resources"] = [
            resource(3, "wrong", "CSV", url=wrong),
            resource(4, "right", "", url=right),
        ]
        self.sealed.return_value.condition_metadata[IDS[2]] = (
            evidence_document(
                format_evidence(wrong, "CSV", "PDF"),
                format_evidence(right),
                start="2020",
                end="2025",
            )
        )
        first = await self.engine.turn(request, "test")
        edit = ConditionEditRequest(
            edit={
                "op": "add",
                "value": {
                    "group": "time",
                    "start_year": 2024,
                    "end_year": 2024,
                },
            },
            state=first.state,
        )
        changed = await self.engine.turn(edit, "test")
        for reply in (first, changed):
            with self.subTest(state=reply.state):
                self.assertEqual("ok", reply.status)
                (card,) = reply.search.cards
                self.assertEqual("match", card.condition_parts["formats"])
                self.assertEqual(["right"], self.link_names(reply))

    async def test_multiple_formats_need_one_named_in_the_message(self):
        state = {
            "topic": "河口監測",
            "formats": formats(["CSV", "PDF"]),
        }
        self.backend.plan = {"kind": "refine"}
        for query, expected in (("2024 only", []), ("CSV", ["測站點位"])):
            with self.subTest(query):
                reply = await self.engine.turn(
                    TurnRequest(query=query, state=state), "test"
                )
                self.assertEqual(expected, self.link_names(reply))
