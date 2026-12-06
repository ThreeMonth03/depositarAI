"""Literal extensions, web-page links and per-source resource evidence."""

import unittest

from search.catalog import resources
from search.tests.fixtures import upload


class LiteralExtensionTests(unittest.TestCase):
    def test_extension_comes_only_from_the_trusted_path(self):
        for url, expected in (
            # Synthetic cases A-E: case, look-alike, query, compound, zip.
            (upload("monitoring.ABC123"), ("abc123",)),
            (upload("monitoring.xabc123"), ("xabc123",)),
            ("https://example.test/download?filename=monitoring.abc123", None),
            (upload("monitoring.csv.gz"), ("gz", "csv.gz")),
            ("https://example.test/files/boundaries.zip", ("zip",)),
            # Never the host, query, fragment or a server program.
            ("https://abc123.example.test/data", None),
            ("https://example.test/report.csv?format=zip", ("csv",)),
            ("https://example.test/report.csv#sheet.zip", ("csv",)),
            ("https://example.test/get.php?file=a.zip", None),
            ("https://example.test/Results.ASPX", None),
            ("https://example.test/files/", None),
            ("https://example.test/download", None),
            # A platform upload names its stored file, even a program or
            # a name without an extension.
            (upload("index.php"), ("php",)),
            (upload("README"), ()),
            (upload("archive."), ()),
        ):
            with self.subTest(url=url):
                self.assertEqual(resources.file_extensions(url), expected)

    def test_extensions_are_normalized_and_bounded(self):
        for url, expected in (
            ("https://example.test/%E7%9B%A3%E6%B8%AC.CSV", ("csv",)),
            ("https://example.test/data.ＣＳＶ", ("csv",)),
            (
                "https://example.test/v1.2.3.tar.gz",
                ("gz", "tar.gz", "3.tar.gz"),
            ),
            ("https://example.test/a.b.c.d.e", ("e", "d.e", "c.d.e")),
            ("https://example.test/report.2024-final.pdf", ("pdf",)),
            ("https://example.test/data." + "x" * 17, None),
            ("https://example.test/map.地圖", None),
            ("https://example.test/.bashrc", None),
            ("https://example.test/a%2Fb.csv", None),
            ("https://example.test/%FF.csv", None),
            ("ftp://example.test/a.csv", None),
            ("https://user:secret@example.test/a.csv", None),
            ("https://[broken/a.csv", None),
            ("data.csv", None),
            ("", None),
        ):
            with self.subTest(url=url):
                self.assertEqual(resources.file_extensions(url), expected)

    def test_condition_values_have_one_canonical_form(self):
        for value, expected in (
            (".ABC123", "abc123"),
            ("csv.gz", "csv.gz"),
            (" .Tar.GZ ", "tar.gz"),
            ("ＣＳＶ", "csv"),
        ):
            with self.subTest(value=value):
                self.assertEqual(resources.literal_extension(value), expected)
        for value in (
            "",
            ".",
            "a.b.c.d",
            "tar..gz",
            "x" * 17,
            "csv/gz",
            "csv gz",
            "c*",
            "地圖",
            "İ",
            None,
            1,
            "x" * 500,
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    resources.literal_extension(value)


class LinkKindTests(unittest.TestCase):
    def test_viewed_pages_are_links_not_downloads(self):
        for url, kind in (
            ("https://www.youtube.com/watch?v=fixture1", "video"),
            ("https://youtu.be/fixture1", "video"),
            ("https://vimeo.com/123456", "video"),
            ("https://map.openaerialmap.org/#/120,23,10", "map"),
            (
                "http://webodm.twgrid.org:8000/public/task/"
                "0a1b2c3d-0000-4000-8000-000000000001/map/",
                "map",
            ),
            ("https://storymaps.arcgis.com/stories/" + "a" * 32, "story_map"),
            ("https://public.tableau.com/views/Fixture/Sheet1", "dashboard"),
            ("https://photos.app.goo.gl/Fixture1", "photo_album"),
            ("https://colab.research.google.com/drive/Fixture1", "notebook"),
            (
                "https://docs.google.com/spreadsheets/d/Fixture1/edit",
                "document_editor",
            ),
            (
                "https://data.depositar.io/dataset/other-dataset",
                "dataset_page",
            ),
        ):
            with self.subTest(url=url):
                self.assertEqual(resources.link_kind(url), kind)
                self.assertIn(kind, resources.LINK_KINDS)

    def test_unknown_pages_and_file_shares_stay_unknown(self):
        for url in (
            # Synthetic case F's path on an unrecognized host.
            "https://www.example.test/watch?v=1",
            "https://www.youtube.com.example.test/watch?v=1",
            "https://drive.google.com/file/d/Fixture1/view",
            "https://drive.google.com/drive/folders/Fixture1",
            "https://docs.google.com/spreadsheets/d/Fixture1/export",
            "https://www.youtube.com/",
            "https://map.openaerialmap.org/tiles/1/2/3.png",
            upload("monitoring.csv"),
            "https://user:secret@www.youtube.com/watch?v=fixture1",
            "ftp://www.youtube.com/watch",
            "",
        ):
            with self.subTest(url=url):
                self.assertIsNone(resources.link_kind(url))


class FormatEvidenceTests(unittest.TestCase):
    def test_each_source_is_kept_separately(self):
        self.assertEqual(
            resources.format_evidence(
                {"format": "SHP", "url": upload("boundaries.zip")}
            ),
            {
                "declared": "SHP",
                "extensions": ["zip"],
                "link": None,
                "content": None,
            },
        )
        self.assertEqual(
            resources.format_evidence(
                {"format": "", "url": "https://youtu.be/fixture1"}
            ),
            {
                "declared": "",
                "extensions": None,
                "link": "video",
                "content": None,
            },
        )
        self.assertEqual(
            resources.format_evidence(
                {"format": "CSV", "url": upload("measurements")}, "CSV"
            )["content"],
            "CSV",
        )

    def test_mime_type_is_never_read(self):
        value = resources.format_evidence(
            {
                "format": "",
                "url": "https://example.test/download?id=1",
                "mimetype": "application/zip",
            }
        )
        self.assertIsNone(value["extensions"])
        self.assertNotIn("application/zip", repr(value))

    def test_invalid_inputs_are_rejected(self):
        for value, content in (
            ({"format": None, "url": ""}, None),
            ({"format": "", "url": None}, None),
            ({"format": "", "url": ""}, "ZIP"),
            ({"format": "", "url": ""}, "csv"),
        ):
            with self.subTest(value=value, content=content):
                with self.assertRaises(ValueError):
                    resources.format_evidence(value, content)


if __name__ == "__main__":
    unittest.main()
