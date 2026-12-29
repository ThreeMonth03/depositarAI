"""Check the datasets reached by a licence and its permitted uses."""

from tests.api.retrieval.fixtures.choices import ChoiceCase

# The licence of each dataset, and whether the site calls it open.
LICENCES = {
    "by": ("cc-by", True),
    "by-nc-sa": ("cc-by-nc-sa", False),
    "taiwan": ("twogd", True),
    "zero": ("cc-zero", True),
    "unspecified": ("notspecified", False),
    "other": ("other", False),
}


class ChoiceSearchTests(ChoiceCase):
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
