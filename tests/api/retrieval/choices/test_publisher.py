"""Check what a publisher's name in a message does to the search."""

from tests.api.retrieval.fixtures.choices import ChoiceCase


def by(title):
    return {"organization": {"id": title, "name": title, "title": title}}


class PublisherNameTests(ChoiceCase):
    def setUp(self):
        super().setUp()
        names = {"moon": "Moon Lab", "east": "East Lab", "water": "Water"}
        self.publish({key: by(title) for key, title in names.items()})

    def test_a_name_filters_only_if_the_planner_says_so(self):
        everything = {"moon", "east", "water"}
        for query, topic, roles, matches in (
            ("tides by Moon Lab", "tides", {"Moon Lab": "include"}, {"moon"}),
            (
                "tides by Moon Lab or East Lab",
                "tides",
                {"Moon Lab or East Lab": "include"},
                {"moon", "east"},
            ),
            (
                "tides not by Moon Lab",
                "tides",
                {"not by Moon Lab": "exclude"},
                {"east", "water"},
            ),
            ("history of Moon Lab", None, {"Moon Lab": "topic"}, everything),
            # The plan contradicts itself, and its topic counts.
            ("history of Moon Lab", None, {"Moon Lab": "include"}, everything),
            ("water quality", None, {"water": "topic"}, everything),
            ("water quality", None, {"water": "unsure"}, everything),
            # It is the whole message, so it is the subject.
            ("water", None, {"water": "unsure"}, everything),
        ):
            with self.subTest(query, roles=roles):
                reply = self.reply(query, topic=topic or query, roles=roles)
                cards = reply["search"]["cards"]
                found = {card["url"].rsplit("/", 1)[-1] for card in cards}
                self.assertEqual(matches, found)
                self.assertEqual([], reply["notices"])
                if matches == everything:
                    self.assertEqual(query, reply["state"]["topic"])
