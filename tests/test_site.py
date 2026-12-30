"""The site file: what it may say, and how it changes a downloaded record."""

import json
import os
import re
import subprocess
import sys
import unittest
import zoneinfo
from pathlib import Path
from unittest.mock import patch

from depositarai.api.conversation.overview import ask as overview
from depositarai.catalog import metadata
from depositarai.operations.metadata_sync import storage
from depositarai.site import (
    _FIELDS,
    PUBLIC,
    SITE,
    SiteError,
    catalog_changes,
    read_site,
    site_settings,
)
from tests.metadata_sync.fixtures import dataset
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


def clocks(zone):
    return {
        "browser": "UTC",
        "browser without one": zone,
        "explain-search": zone,
        "trial of an agent": zone,
    }


class SiteFileTests(unittest.TestCase):
    def test_depositar_is_the_default(self):
        self.assertEqual("https://data.depositar.io", SITE.address)
        self.assertEqual({"zh": "depositar", "en": "depositar"}, SITE.name)
        self.assertEqual(("", [], {}), (SITE.filter, SITE.types, SITE.fields))
        self.assertEqual(
            ("Taiwan", "Asia/Taipei"), (SITE.country, SITE.timezone)
        )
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
                        "title": "Open Data",
                    }
                },
                "download": [
                    ["address", OTHER["address"]],
                    ["name", "Open Data"],
                ],
                "clocks": clocks("Asia/Taipei"),
            },
            json.loads(started.stdout),
        )

    def test_both_names_change_the_page_but_keep_the_catalog(self):
        name = {"zh": "公開資料", "en": "Public Data"}
        self.assertEqual(site().source(), site(name=name).source())
        self.assertEqual(
            {"address", "filter", "types", "fields"}, site().source().keys()
        )
        report = json.loads(start(json.dumps({**OTHER, "name": name})).stdout)
        self.assertEqual(name, report["reply"]["site"]["name"])
        self.assertEqual(["name", name["en"]], report["download"][1])

    def test_the_download_keeps_the_names_but_no_title_country_or_clock(self):
        for absent in (None, ""):
            self.assertEqual("", site_settings(absent))
        given = {
            **OTHER,
            "title": "City Search",
            "country": "Canada",
            "timezone": "America/Toronto",
        }
        self.assertEqual(OTHER, json.loads(site_settings(given)))
        self.assertEqual(OTHER, json.loads(site_settings(json.dumps(given))))

    def test_each_saved_copy_must_match_the_catalog(self):
        first = {**OTHER, "filter": ""}
        nightly = {**OTHER, "types": []}
        self.assertEqual(
            "filter, types", catalog_changes(OTHER, first, nightly)
        )
        self.assertEqual("", catalog_changes(OTHER, OTHER, json.dumps(OTHER)))
        self.assertEqual("", catalog_changes(None, "", SITE.settings()))

    def test_the_clock_of_the_site_counts_if_the_browser_names_none(self):
        started = start(json.dumps({**OTHER, "timezone": "America/Toronto"}))
        self.assertEqual(
            clocks("America/Toronto"), json.loads(started.stdout)["clocks"]
        )

    def test_a_title_is_for_visitors_and_keeps_the_catalog(self):
        for given in (OTHER, vars(SITE)):
            before, after = (
                json.loads(start(json.dumps({**given, **title})).stdout)
                for title in ({}, {"title": "City Search"})
            )
            with self.subTest(address=given["address"]):
                shown = after.pop("reply")["site"]
                self.assertEqual("City Search", shown["title"])
                self.assertEqual(given["name"], shown["name"])
                before.pop("reply")
                self.assertEqual(before, after)

    def test_the_country_and_the_clock_keep_the_catalog(self):
        zones = ("America/Toronto", "UTC", "Asia/Kolkata", "Etc/GMT+5")
        for zone in zones:
            with self.subTest(zone=zone):
                given = site(country="Côte d’Ivoire", timezone=zone)
                self.assertEqual(zone, given.timezone)
                self.assertEqual(site().source(), given.source())
                # The pages keep the logo and the pictures of the site.
                self.assertEqual(site(), given)

    def test_without_a_list_of_time_zones_only_the_default_works(self):
        self.addCleanup(zoneinfo.reset_tzpath)
        zoneinfo.reset_tzpath(to=())
        # Python also looks for them in a package of this name.
        with patch.dict(sys.modules, tzdata=None):
            self.assertEqual("Asia/Taipei", site().timezone)
            with self.assertRaisesRegex(SiteError, "this machine knows"):
                site(timezone="America/Toronto")

    def test_a_foreign_catalog_has_no_taiwanese_help_number(self):
        process = subprocess.run(
            [
                sys.executable,
                "-c",
                "from depositarai.api.conversation.wire.public_replies "
                "import MESSAGES; print(MESSAGES['distress'])",
            ],
            env={**os.environ, "DEPOSITAR_SITE": json.dumps(OTHER)},
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertNotIn("1925", process.stdout)
        self.assertIn("當地", process.stdout)

    def test_a_wrong_file_stops_the_start(self):
        started = start('{"address": "https://open.example.org"}')
        self.assertNotEqual(0, started.returncode)
        self.assertIn("SiteError", started.stderr)
        with (
            patch("depositarai.site.strict_json", side_effect=RuntimeError),
            self.assertRaises(RuntimeError),
        ):
            read_site(b"{}")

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
            {"title": ""},
            {"title": None},
            {"title": " Search"},
            {"title": "a" * 41},
            {"country": ""},
            {"country": None},
            {"country": "Can\nada"},
            {"country": "a" * 61},
            {"timezone": ""},
            {"timezone": None},
            {"timezone": ["UTC"]},
            {"timezone": "Toronto"},
            {"timezone": "America"},
            {"timezone": "../UTC"},
            {"timezone": "/etc/localtime"},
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
            {"fields": {"title": []}},
            {"fields": {"title": ["a", "b..c"]}},
            {"fields": {"title": ["a", "b.c.d.e.f.g"]}},
            {"fields": {"title": ["a", None]}},
            {"fields": {"title": [["a"]]}},
        ):
            with self.subTest(changes=changes), self.assertRaises(SiteError):
                site(**changes)
        missing = {k: v for k, v in OTHER.items() if k != "name"}
        for raw in (b"", b"[]", b"{", b"\xff", json.dumps(missing).encode()):
            with self.subTest(raw=raw), self.assertRaises(SiteError):
                read_site(raw)

    def test_the_message_names_the_wrong_value_and_what_is_expected(self):
        for changes, message in (
            (
                {"address": "https://user:geheim@ckan.example.org"},
                r"site\.address: expected https, a host name.*",
            ),
            ({"name": "Open Data"}, r"site\.name: expected zh and en.*"),
            ({"filter": "a b"}, r"site\.filter: expected one part.*"),
            ({"types": "info"}, r"site\.types: expected a list.*"),
            (
                {"fields": {"tags": "geheim"}},
                r"site\.fields: unknown field 'tags'\. Use only .*",
            ),
            (
                {"fields": {"title": "geheim..b"}},
                r"site\.fields\.title: expected one to five names.*",
            ),
            ({"fields": []}, r"site\.fields: expected a table.*"),
            (
                {"fields": {"a\n\x1b[2J": "x"}},
                r"site\.fields: unknown field 'key'\. .*",
            ),
            (
                {"https://example.org/?key=geheim": "x"},
                r"site: unknown key 'key'\. .*",
            ),
            (
                {"fields": {"https://example.org/?key=geheim": "x"}},
                r"site\.fields: unknown field 'key'\. .*",
            ),
            (
                {"adress": "geheim"},
                r"site: unknown key 'adress'\. Use only address, name, .*",
            ),
            ({"a\n" + "b" * 99: "x"}, r"site: unknown key 'key'\. .*"),
            (
                {"filter": 1, "types": 1},
                r"site\.filter: .*\nsite\.types: .*",
            ),
            ({"country": 1}, r"site\.country: expected its English name.*"),
            (
                {"timezone": "Toronto"},
                r"site\.timezone: expected a time zone that this machine .*",
            ),
        ):
            with (
                self.subTest(changes=changes),
                self.assertRaisesRegex(SiteError, f"^{message}$") as caught,
            ):
                site(**changes)
            self.assertNotIn("geheim", str(caught.exception))

    def test_only_the_address_and_the_name_are_needed(self):
        short = {k: OTHER[k] for k in ("address", "name")}
        read = read_site(json.dumps(short).encode())
        defaults = {"filter": "", "types": [], "fields": {}}
        self.assertEqual({**short, **defaults}, read.settings())
        self.assertEqual(
            {"address": short["address"], **defaults}, read.source()
        )
        with self.assertRaises(SiteError) as caught:
            read_site(b"{}")
        self.assertEqual(
            "site.address is missing: expected https, a host name and at "
            "most a path, without a last slash\n"
            "site.name is missing: expected zh and en, each with 1 to 60 "
            "characters",
            str(caught.exception),
        )
        for raw in (b"site.json", b"[]", b'"geheim"'):
            with (
                self.subTest(raw=raw),
                self.assertRaisesRegex(
                    SiteError, "^site: expected a table with address and name"
                ),
            ):
                read_site(raw)


class TranslationTests(unittest.TestCase):
    def test_site_limits_and_title_independence(self):
        reader = site(
            name={"en": "x" * 60, "zh": "水"},
            title="x" * 40,
            fields={"keywords": "a.b.c.d.e"},
        )
        self.assertNotIn("title", reader.source())
        self.assertEqual(reader.title, "x" * 40)
        mapped = reader.translate(
            {"a": {"b": {"c": {"d": {"e": ["water", "rain"]}}}}}
        )
        self.assertEqual(mapped["keywords"], ["water", "rain"])

    def test_list_paths_keep_multiple_values_and_skip_missing_fields(self):
        reader = site(fields={"keywords": "extras.keywords"})
        mapped = reader.translate(
            {"extras": [{"key": "other"}, {"keywords": ["water", "rain"]}]}
        )
        self.assertEqual(mapped["keywords"], ["water", "rain"])
        packed = reader.translate(
            {"extras": [{"key": "other"}, {"keywords": '["water","rain"]'}]}
        )
        self.assertEqual(packed["keywords"], ["water", "rain"])
        mixed = reader.translate(
            {"extras": [{"keywords": ['["water"]', "rain"]}]}
        )
        self.assertEqual(mixed["keywords"], ['["water"]', "rain"])

    def test_only_dates_take_a_number_as_a_year(self):
        reader = site(fields={"created_time": "year", "title": "number"})
        for year, expected in ((2015, "2015"), (True, True)):
            row = reader.translate({"year": year, "number": 7})
            self.assertEqual(expected, row["created_time"])
            self.assertEqual(7, row["title"])
        row = reader.translate({"year": "0001", "number": "0001"})
        self.assertIsNone(row["created_time"])
        self.assertEqual("0001", row["title"])

    def test_an_extra_is_found_only_by_its_own_name(self):
        extras = [
            {"key": "topic", "value": "water", "state": "active"},
            {"key": "grant", "value": "A-1", "state": "active"},
        ]
        for name in ("key", "value", "state"):
            with self.subTest(name=name):
                reader = site(fields={"notes": [f"extras.{name}", "notes"]})
                record = {"notes": "Rain", "extras": extras}
                self.assertEqual("Rain", reader.translate(record)["notes"])
                own = {"key": name, "value": "Rivers"}
                record["extras"] = [*extras, own]
                self.assertEqual("Rivers", reader.translate(record)["notes"])

    def test_first_populated_path_wins_in_the_original_record(self):
        fields = {
            "title": ["title_translated.en", "title"],
            "notes": ["title", "notes"],
            "start_time": ["first", "second"],
            "language": ["languages.en", "language"],
        }
        reader = site(fields=fields)
        self.assertEqual(fields, reader.source()["fields"])
        for english, expected in (
            ("Rivers", "Rivers"),
            (None, "河川"),
            ("  ", "河川"),
            ([], "河川"),
        ):
            with self.subTest(english=english):
                record = dataset(
                    title="河川",
                    title_translated={"zh": "河川", "en": english},
                    first="0001-01-01",
                    second="2025-01-01T12:00:00",
                    languages={"en": ["", " "]},
                    language=["zho"],
                )
                mapped = reader.translate(record)
                self.assertEqual(expected, mapped["title"])
                self.assertEqual("河川", mapped["notes"])
                self.assertEqual(["zho"], mapped["language"])
                self.assertEqual("2025-01-01", mapped["start_time"])
                metadata.normalize_package(mapped, {})

    def test_fluent_and_scheming_lists(self):
        reader = site(fields={"keywords": ["topics.en", "topics.zh"]})
        for value in (["水", "water"], '["水", "water"]'):
            with self.subTest(value=value):
                mapped = reader.translate(
                    dataset(topics={"en": "[]", "zh": value})
                )
                self.assertEqual(["水", "water"], mapped["keywords"])
                metadata.normalize_package(mapped, {})
        single = site(fields={"keywords": "topics"})
        mapped = single.translate(dataset(topics='["水", "water"]'))
        self.assertEqual(["水", "water"], mapped["keywords"])
        extras = site(fields={"keywords": "extras.topics"})
        record = dataset(extras=[{"key": "topics", "value": '["水","water"]'}])
        self.assertEqual(["水", "water"], extras.translate(record)["keywords"])
        self.assertEqual(
            ["[water]"],
            single.translate(dataset(topics="[water]"))["keywords"],
        )

    def test_the_page_names_each_field_that_the_catalog_reads(self):
        page = (
            Path(__file__)
            .parents[1]
            .joinpath("docs/guide/operations/another-ckan-site.md")
        )
        [table] = re.findall(
            r"^\| Our field .*\n((?:\|.*\n)+)", page.read_text(), re.M
        )
        named = {
            name
            for row in table.splitlines()
            for name in re.findall(r"`(\w+)`", row.split("|")[1])
        }
        self.assertEqual(_FIELDS, named)

        def corpus(**fields):
            return metadata.normalize_package(dataset(**fields), {})[2]

        values = dict.fromkeys(_FIELDS, "Bridges")
        values |= {key: ["a"] for key in ("keywords", "language", "data_type")}
        values |= dict.fromkeys(
            ("start_time", "end_time", "created_time"), "2020-02-03"
        )
        values["spatial"] = '{"type": "Point", "coordinates": [121.5, 25.0]}'
        for field, value in values.items():
            with self.subTest(field=field):
                self.assertNotEqual(corpus(), corpus(**{field: value}))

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
            ("0001-05-01 00:00", None),
            ("0001-05", None),
            ("0001", None),
            ("0011", "0011"),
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
