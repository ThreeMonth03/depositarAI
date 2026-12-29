"""Check the included and excluded values of every choice."""

from depositarai.catalog.choices import CKAN_CHOICES
from tests.api.retrieval.fixtures.choices import ChoiceCase
from tests.support.dataset_fixtures import formats
from tests.support.sealed_catalog_fixture import _record


class ChoiceSearchTests(ChoiceCase):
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
