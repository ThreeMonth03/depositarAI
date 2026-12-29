import unittest
from unittest.mock import patch

from depositarai.api.retrieval.card_fields import (
    card_coverage,
    licence_line,
    validate_card_presentation,
)
from depositarai.api.retrieval.results import catalog_card
from depositarai.catalog.licences import card_licence
from depositarai.conditions.predicates import condition_fields
from depositarai.conditions.query import classify_parts
from tests.support.dataset_fixtures import (
    condition_document,
    formats,
)
from tests.support.sealed_catalog_fixture import SealedCatalogFixture, _record


def test_coverage_does_not_project_file_formats():
    row = condition_document("2020", "2021", formats=["CSV", "PDF"])
    with patch(
        "depositarai.conditions.predicates._project_formats",
        return_value={},
    ) as files:
        assert card_coverage(row)["start"] == "2020"
    files.assert_not_called()


def test_a_card_and_the_filter_see_the_same_licence():
    rows = (
        ("cc-by", "Creative Commons Attribution", True),
        ("cc-by", "CC BY 4.0", True),
        ("cc-by", "Creative Commons Attribution 3.0 France", True),
        ("cc-by-sa", "Creative Commons Attribution Share-Alike 2.0", True),
        ("cc-by", "Creative Commons Attribution Share-Alike 2.0", True),
        ("cc-by", "Creative Commons Attribution 4.0 NonCommercial", True),
        ("cc-by", "Creative Commons Attribution 3.0 New Zealand", True),
        ("cc-by-sa", "CC BY-SA 3.0", True),
        ("cc-by", "CC-BY 4.0", True),
        ("cc-by", "cc-by 2.01 International", True),
        ("cc-by", "CC-BY 4x0", True),
        ("cc-by", "CC-BY 4.0 with restrictions", True),
        ("cc-by-sa", "CC-BY-SA 4.0", True),
        ("cc-by-nc-sa", "CC-BY-NC-SA 4.0", False),
        ("cc-by", "CC-BY-NC-SA 4.0", True),
        ("cc-by", "CC BY-NC-SA 4.0", False),
        ("cc-by-nc-sa", "CC BY-NC-SA", False),
        # The words of a record can look like an ID or a group of ours.
        ("other-open", "cc-by", True),
        ("my-own", "open", False),
        ("my-own", "cc-zero", False),
        ("station-1", "<b>Terms</b> of the station", False),
        ("station-1", "", False),
        ("open", "open", False),
        ("notspecified", "License not specified", False),
        ("UNKNOWN", "UNKNOWN", False),
        ("", "", False),
    )
    built = SealedCatalogFixture(
        [
            _record(n, f"d-{n}")
            | {"license_id": name, "license_title": title, "isopen": is_open}
            for n, (name, title, is_open) in enumerate(rows)
        ]
    )
    built.close()
    wanted = {"licence": formats(["open"])}
    metadata = built.bundle.condition_metadata
    documents = sorted(
        built.bundle.documents, key=lambda document: document["dataset_id"]
    )
    found = []
    for document in documents:
        record = metadata[document["dataset_id"]]
        parts = classify_parts(condition_fields(record), wanted)
        licence = card_licence(document, record)
        assert catalog_card(document, record, 1)["licence"] == licence
        if licence == {"text": "CC BY 4.0"}:
            assert licence_line(document, record) == (
                "授權 — CC BY 4.0",
                "Licence — CC BY 4.0",
            )
        found.append((licence, parts["licence"]))
    assert found == [
        ({"id": "cc-by"}, "match"),
        ({"text": "CC BY 4.0"}, "match"),
        ({"text": "Creative Commons Attribution 3.0 France"}, "match"),
        ({"text": "Creative Commons Attribution Share-Alike 2.0"}, "match"),
        ({"id": "cc-by"}, "match"),
        ({"id": "cc-by"}, "match"),
        ({"text": "Creative Commons Attribution 3.0 New Zealand"}, "match"),
        ({"text": "CC BY-SA 3.0"}, "match"),
        ({"text": "CC-BY 4.0"}, "match"),
        ({"text": "cc-by 2.01 International"}, "match"),
        ({"id": "cc-by"}, "match"),
        ({"id": "cc-by"}, "match"),
        ({"text": "CC-BY-SA 4.0"}, "match"),
        ({"text": "CC-BY-NC-SA 4.0"}, "outside"),
        ({"id": "cc-by"}, "match"),
        ({"id": "cc-by"}, "outside"),
        ({"id": "cc-by-nc-sa"}, "outside"),
        ({"text": "cc-by"}, "match"),
        ({"text": "open"}, "outside"),
        ({"text": "cc-zero"}, "outside"),
        # The catalog drops markup.
        ({"text": "Terms of the station"}, "outside"),
        ({"text": "station-1"}, "outside"),
        (None, "unknown"),
        (None, "unknown"),
        (None, "unknown"),
        (None, "unknown"),
    ]


def test_a_card_names_only_a_known_edition_or_country():
    name = "Creative Commons Attribution"
    document = {"license_title": ""}
    for end, known in {
        "4.0": True,
        "4.0 International": True,
        "3.0 Unported": True,
        "2.5 Generic": True,
        "3.0 Taiwan": True,
        "3.0 United Arab Emirates": True,
        "3.0 NoDerivs": False,
        "3.0 France NoDerivs": False,
        "4.0 with restrictions": False,
        "4.0 All rights reserved": False,
        "4.0 Anything Else": False,
        # The list of the countries has no codes.
        "2.1 JP": False,
    }.items():
        document["license_title"] = title = f"{name} {end}"
        licence = card_licence(document, {"licence": ["cc-by"]})
        assert licence == ({"text": title} if known else {"id": "cc-by"})


class CardFieldTests(unittest.TestCase):
    def test_a_card_accepts_one_or_two_whole_file_names(self):
        long_name = "水" * 156 + ".csv"
        for names in ([long_name], [long_name, "water depth.csv"]):
            copy = validate_card_presentation({"file_names": names})
            self.assertEqual(copy["file_names"], names)
            self.assertIsNot(copy["file_names"], names)

        class Names(list):
            pass

        for invalid in (
            Names(["depth.csv"]),
            "ab",
            [],
            ["a", "b", "c"],
            ["depth.csv", " "],
            [""],
            [12],
            [long_name + "x"],
        ):
            with self.subTest(names=invalid), self.assertRaises(ValueError):
                validate_card_presentation({"file_names": invalid})

    def test_file_names_obey_the_card_text_rules(self):
        for name in (
            "water  depth.csv",
            "water depth.csv ",
            "Ｄepth.csv",
            "\u200b",
            "water\nlevels.csv",
            "水位\u202ecsv",
            "daily\u2028depths.csv",
            "daily\u2029depths.csv",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate_card_presentation({"file_names": [name]})

    def test_file_description_validation_copies_and_bounds_each_pair(self):
        file = {"name": "water.csv", "text": "河口逐日鹽度"}
        data = {"file_descriptions": [file]}
        copy = validate_card_presentation(data)
        self.assertIsNot(file, copy["file_descriptions"][0])
        for entries in (
            [],
            [file, file],
            [{**file, "name": ""}],
            [{**file, "text": "字" * 321}],
            [{**file, "id": "private"}],
        ):
            with self.assertRaises(ValueError):
                validate_card_presentation({"file_descriptions": entries})
