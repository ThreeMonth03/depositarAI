"""Check the file access filter on current and older catalogs."""

from depositarai.catalog.resources import publisher_url
from tests.api.retrieval.fixtures.choices import ChoiceCase
from tests.support.dataset_fixtures import formats
from tests.support.sealed_catalog_fixture import _record


class ChoiceSearchTests(ChoiceCase):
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
