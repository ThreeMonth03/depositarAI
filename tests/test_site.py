"""The site file: what it may say, and how it changes a downloaded record."""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from depositarai.api.conversation.overview import ask as overview
from depositarai.catalog import metadata
from depositarai.limits import LIMITS
from depositarai.operations.metadata_sync import storage
from depositarai.site import PUBLIC, SITE, SiteError, read_site
from tests.metadata_sync.test_source import dataset
from tests.support.site_report import FILE

OTHER = {
    "address": "https://open.example.org/data",
    "name": {"zh": "開放資料", "en": "Open Data"},
    "filter": "organization:parks",
    "types": ["info"],
    "fields": {
        "keywords": "keywords.en",
        "data_type": "subject",
        "language": "resources.language",
        "start_time": "coverage_start",
        "end_time": "coverage_end",
        "spatial": "extras.spatial",
    },
}
BUSES = {
    "label": {"zh": "公車", "en": "Buses"},
    "query": {"zh": "找公車路線資料", "en": "Find data about bus routes"},
}


def site(**changes):
    return read_site(json.dumps({**OTHER, **changes}).encode())


def start(text):
    """Start the product with this site file and report what it uses."""
    return subprocess.run(
        [sys.executable, "-m", "tests.support.site_report"],
        cwd=Path(__file__).parents[1],
        env={**os.environ, "DEPOSITAR_SITE": text},
        capture_output=True,
        text=True,
        timeout=60,
    )


class SiteFileTests(unittest.TestCase):
    def test_depositar_is_the_default(self):
        self.assertEqual("https://data.depositar.io", SITE.address)
        self.assertEqual({"zh": "depositar", "en": "depositar"}, SITE.name)
        self.assertEqual(("", [], {}), (SITE.filter, SITE.types, SITE.fields))
        # The page of depositar gets the same replies as before, and its
        # caches stay valid.
        self.assertEqual({}, PUBLIC)
        self.assertNotIn("site", storage.MARKER)
        self.assertIn(
            "You help people choose datasets on depositar, a public research "
            "data\nrepository.",
            overview.prompt(english=True),
        )

    def test_every_part_of_the_product_uses_a_file_in_the_environment(self):
        started = start(json.dumps(OTHER))
        self.assertEqual("", started.stderr)
        dataset_url = OTHER["address"] + "/dataset/bridges"
        self.assertEqual(
            {
                "link": dataset_url,
                "pasted_link": "/dataset/bridges",
                "link_kind": ["dataset_page", None],
                "upload": [["xyz"], None],
                "documents": [FILE, "/a%20b..c/.d.csv"],
                "cache": {
                    "schema_version": 1,
                    "kind": "depositar-public-metadata-cache",
                    "endpoint": OTHER["address"]
                    + "/api/3/action/package_search",
                    "site": OTHER,
                },
                "search": OTHER["address"] + "/api/3/action/package_search",
                "filters": [
                    ["organization:parks"],
                    ["organization:parks AND id:{a TO *]"],
                ],
                "visibility": OTHER["address"] + "/api/3/action/",
                "prompt": True,
                "reply": {
                    "site": {
                        "address": OTHER["address"],
                        "name": OTHER["name"],
                        "examples": [],
                    }
                },
                "download": [
                    ["address", OTHER["address"]],
                    ["name", "Open Data"],
                ],
            },
            json.loads(started.stdout),
        )

    def test_other_examples_reach_the_page_and_leave_the_catalog_alone(self):
        ours = {**vars(SITE), "examples": [BUSES]}
        for given, cache in (
            (ours, storage.MARKER),
            ({**OTHER, "examples": [BUSES]}, {"site": OTHER}),
        ):
            with self.subTest(address=given["address"]):
                started = json.loads(start(json.dumps(given)).stdout)
                self.assertEqual(
                    {key: given[key] for key in ("address", "name")}
                    | {"examples": [BUSES]},
                    started["reply"]["site"],
                )
                # A cache with another marker is copied again.
                self.assertEqual(
                    cache.get("site"), started["cache"].get("site")
                )

    def test_an_example_can_be_as_long_as_a_question(self):
        def example(length):
            query = dict.fromkeys(("zh", "en"), "水" * length)
            return site(examples=[{**BUSES, "query": query}])

        longest = LIMITS["questionCharacters"]
        self.assertEqual(1, len(example(longest).examples))
        with self.assertRaises(SiteError):
            example(longest + 1)

    def test_a_wrong_file_stops_the_start(self):
        started = start('{"address": "https://open.example.org"}')
        self.assertNotEqual(0, started.returncode)
        self.assertIn("SiteError", started.stderr)

    def test_addresses(self):
        for address in (
            "https://ckan.example.org",
            "https://ckan.example.org/data/ckan-2.1",
            "https://xn--bcher-kva.example",
        ):
            with self.subTest(address=address):
                self.assertEqual(address, site(address=address).address)
        for address in (
            "http://ckan.example.org",
            "https://ckan.example.org/",
            "https://ckan.example.org:8443",
            "https://user@ckan.example.org",
            "https://user:word@ckan.example.org",
            "https://ckan.example.org?x=1",
            "https://ckan.example.org#x",
            "https://ckan.example.org/a/../b",
            "https://ckan.example.org/..",
            "https://ckan.example.org//b",
            "https://ckan.example.org/a%2fb",
            "https://ckan.example.org\n",
            "https://ckan.example.org\\@other.example",
            "https://Ckan.example.org",
            "https://bücher.example",
            "https://localhost",
            "https://127.0.0.1",
            "https://[::1]",
            "//ckan.example.org",
            "",
            None,
            ["https://ckan.example.org"],
        ):
            with self.subTest(address=address), self.assertRaises(SiteError):
                site(address=address)

    def test_other_values_that_are_refused(self):
        for changes in (
            {"unknown": 1},
            {"name": "Open Data"},
            {"name": {"en": "Open Data"}},
            {"name": {"zh": "", "en": "Open Data"}},
            {"name": {"zh": "a\nb", "en": "Open Data"}},
            {"name": {"zh": "a" * 61, "en": "Open Data"}},
            {"filter": "organization:parks OR private:true"},
            {"filter": "*:*"},
            {"filter": None},
            {"types": "info"},
            {"types": [1]},
            {"fields": []},
            {"fields": {"private": "public"}},
            {"fields": {"id": "uuid"}},
            {"fields": {"title": ""}},
            {"fields": {"title": "a..b"}},
            {"fields": {"title": ["a"]}},
            {"examples": BUSES},
            {"examples": ["Find data about bus routes"]},
            {"examples": [BUSES] * 4},
            {"examples": [{"query": BUSES["query"]}]},
            {"examples": [{**BUSES, "label": "Buses"}]},
            {"examples": [{**BUSES, "label": {"en": "Buses"}}]},
            {"examples": [{**BUSES, "label": {"zh": "a" * 61, "en": "a"}}]},
            {"examples": [{**BUSES, "query": {"zh": "a\nb", "en": "a"}}]},
        ):
            with self.subTest(changes=changes), self.assertRaises(SiteError):
                site(**changes)
        missing = {k: v for k, v in OTHER.items() if k != "filter"}
        for raw in (b"", b"[]", b"{", b"\xff", json.dumps(missing).encode()):
            with self.subTest(raw=raw), self.assertRaises(SiteError):
                read_site(raw)

    def test_the_message_names_the_wrong_value_and_what_is_expected(self):
        for changes, message in (
            (
                {"address": "https://user:geheim@ckan.example.org"},
                r"address: expected https, a host name",
            ),
            ({"name": "Open Data"}, "name: expected zh and en"),
            ({"filter": "a b"}, "filter: expected one part"),
            ({"types": "info"}, "types: expected a list"),
            ({"fields": {"tags": "tags"}}, r"fields\.'tags': expected one of"),
            ({"fields": {"title": "a..b"}}, r"fields\.title: .* a path of 1"),
            ({"fields": []}, "fields: expected one of"),
            ({"examples": ["geheim"]}, "examples: expected at most 3, each"),
            ({"fields": {"a\n\x1b[2J": "x"}}, r"fields\.'a\\n\\x1b\[2J': "),
            ({"adress": "x"}, "unknown key 'adress'$"),
            ({"a\n" + "b" * 99: "x"}, r"unknown key 'a\\nb{38}$"),
            ({"filter": 1, "types": 1}, "filter: .*; types: "),
        ):
            with (
                self.subTest(changes=changes),
                self.assertRaisesRegex(
                    SiteError, "^site file: .*" + message
                ) as caught,
            ):
                site(**changes)
            self.assertNotIn("geheim", str(caught.exception))


class TranslationTests(unittest.TestCase):
    def test_a_record_of_depositar_stays_the_same(self):
        record = dataset(
            language=["zho"], start_time="2020-01-01T00:00:00", own="x"
        )
        self.assertIs(record, SITE.translate(record))

    def test_another_site_gets_our_fields_and_keeps_its_own(self):
        record = dataset(
            type="info",
            keywords={"en": ["bridges", "roads"], "fr": ["ponts"]},
            subject="economics",
            coverage_start="2020-02-03 00:00:00",
            coverage_end="0001-01-01T00:00:00",
            resources=[
                {"language": "en"},
                {"language": ["en", "fr"]},
                {"language": ""},
                {},
            ],
            extras=[{"key": "spatial", "value": '{"type":"Point"}'}],
        )
        before = json.dumps(record)
        translated = site().translate(record)
        self.assertEqual(before, json.dumps(record))
        self.assertEqual(
            {
                **record,
                "type": "dataset",
                "keywords": ["bridges", "roads"],
                "data_type": ["economics"],
                "language": ["en", "fr"],
                "start_time": "2020-02-03",
                "end_time": None,
                "spatial": '{"type":"Point"}',
            },
            translated,
        )
        with self.assertRaises(metadata.MetadataError):
            metadata.normalize_package(record, {})
        corpus = metadata.normalize_package(translated, {})[2]
        self.assertEqual(["economics"], corpus["data_type"])
        self.assertEqual("2020-02-03", corpus["temporal"]["start"])

    def test_a_missing_or_empty_text_is_no_value(self):
        for changes in ({}, {"tongue": None}, {"tongue": " "}):
            with self.subTest(changes=changes):
                record = site(fields={"language": "tongue"}).translate(
                    dataset(**changes)
                )
                self.assertEqual([], record["language"])
                metadata.normalize_package(record, {})

    def test_only_a_time_of_day_is_cut_from_a_date(self):
        reader = site(fields={"start_time": "from"})
        for value, expected in (
            ("2020-02-03", "2020-02-03"),
            ("2020-02-03T10:00:00+08:00", "2020-02-03"),
            ("2020-02", "2020-02"),
            ("January 2020 to May 2020", "January 2020 to May 2020"),
            ("0001-01-01", None),
            (["2020-02-03 10:00"], "2020-02-03"),
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    expected,
                    reader.translate(dataset(**{"from": value}))["start_time"],
                )

    def test_the_catalog_still_refuses_a_value_of_the_wrong_kind(self):
        reader = site(fields={"keywords": "words", "title": "titles"})
        for changes in (
            {"words": [{"name": "water"}]},
            {"words": [["water"], 3]},
            {"words": "water", "titles": ["one", "two"]},
        ):
            with (
                self.subTest(changes=changes),
                self.assertRaises(metadata.MetadataError),
            ):
                metadata.normalize_package(
                    reader.translate(dataset(**changes)), {}
                )
        self.assertEqual("text", reader.translate("text"))


if __name__ == "__main__":
    unittest.main()
