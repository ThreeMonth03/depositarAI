"""Literal extensions, web-page links and per-source resource evidence."""

import unittest

from depositarai.catalog import formats
from tests.support.dataset_fixtures import upload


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
            # A platform upload names its stored file, even a program,
            # a number or a name without an extension.
            (upload("index.php"), ("php",)),
            (upload("archive.zip.001"), ("001", "zip.001")),
            (upload("README"), ()),
            (upload("archive."), ()),
        ):
            with self.subTest(url=url):
                self.assertEqual(formats.file_extensions(url), expected)

    def test_external_suffix_counts_only_when_it_names_a_format(self):
        # An unknown external suffix is rarely a file name; trusting it
        # would make "no .zip" provable for a landing page.
        for url in (
            "https://doi.org/10.5281/zenodo.1234567",
            "https://doi.org/10.6084/m9.figshare.12345",
            "https://github.com/fixture/d3.js",
            "https://example.test/api/v1.2",
            "https://example.test/cgi-bin/ows.fcgi?outputformat=shape-zip",
            "https://example.test/page.php5",
            "https://example.test/page.phtml",
            "https://example.test/index.shtml",
            "https://example.test/files/monitoring.abc123",
        ):
            with self.subTest(url=url):
                self.assertIsNone(formats.file_extensions(url))
                self.assertIsNone(formats.link_kind(url))

    def test_resolvers_and_archives_never_name_a_file(self):
        for url in (
            "https://doi.org/10.1000/fixture.pdf",
            "https://dx.doi.org/10.1000/fixture.zip",
            "https://hdl.handle.net/11536/fixture.csv",
            # The embedded domain is not a file name.
            "https://web.archive.org/web/2020/https://www.example.org",
            "https://web.archive.org/web/2020/example.test/a.csv",
            "https://archive.example.test/1/https://example.test/a.zip",
            "https://archive.example.test/1/http:/example.test/a.zip",
            "https://archive.example.test/1/HTTPS%3A//example.test/a.zip",
        ):
            with self.subTest(url=url):
                self.assertIsNone(formats.file_extensions(url))
        # The same file names on an ordinary host are trusted.
        self.assertEqual(
            formats.file_extensions("https://example.test/fixture.pdf"),
            ("pdf",),
        )

    def test_extensions_are_normalized_and_bounded(self):
        for url, expected in (
            ("https://example.test/%E7%9B%A3%E6%B8%AC.CSV", ("csv",)),
            ("https://example.test/data.ＣＳＶ", ("csv",)),
            (
                "https://example.test/v1.2.3.tar.gz",
                ("gz", "tar.gz", "3.tar.gz"),
            ),
            (upload("a.b.c.d.e"), ("e", "d.e", "c.d.e")),
            ("https://example.test/report.2024-final.pdf", ("pdf",)),
            (upload("data." + "x" * 17), ()),
            (upload("map.地圖"), ()),
            (upload(".bashrc"), ()),
            ("https://example.test/a%2Fb.csv", None),
            ("https://example.test/%FF.csv", None),
            ("ftp://example.test/a.csv", None),
            ("https://user:secret@example.test/a.csv", None),
            ("https://[broken/a.csv", None),
            ("data.csv", None),
            ("", None),
        ):
            with self.subTest(url=url):
                self.assertEqual(formats.file_extensions(url), expected)

    def test_condition_values_have_one_canonical_form(self):
        for value, expected in (
            (".ABC123", "abc123"),
            ("csv.gz", "csv.gz"),
            (" .Tar.GZ ", "tar.gz"),
            ("ＣＳＶ", "csv"),
        ):
            with self.subTest(value=value):
                self.assertEqual(formats.literal_extension(value), expected)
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
                    formats.literal_extension(value)


class LinkKindTests(unittest.TestCase):
    def test_sign_in_pages_and_html_uploads(self):
        for url in (
            "https://example.org/user/Login.php?file=data.csv",
            "https://example.org/auth/sign_in",
            "https://example.org/landing%2EHTML#download",
        ):
            with self.subTest(url=url):
                self.assertIsNone(formats.file_url(url))
        for url in (upload("index.html"), upload("login")):
            with self.subTest(url=url):
                self.assertEqual(formats.file_url(url), url)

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
            ("https://www.google.com/maps", "map"),
            ("https://www.google.com/maps/@25.03,121.56,15z", "map"),
            ("https://www.google.com/maps/place/Fixture/@25,121,15z", "map"),
            ("https://www.google.com/maps/d/viewer?mid=Fixture1", "map"),
            ("https://www.google.com/maps/d/u/0/edit?mid=Fixture1", "map"),
            ("https://www.google.com/maps/embed?pb=Fixture1", "map"),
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
                self.assertEqual(formats.link_kind(url), kind)
                self.assertIn(kind, formats.LINK_KINDS)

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
            # Map exports, thumbnails and tiles are downloads.
            "https://www.google.com/maps/d/kml?mid=Fixture1",
            "https://www.google.com/maps/d/u/0/kml?mid=Fixture1&forcekml=1",
            "https://www.google.com/maps/d/thumbnail?mid=Fixture1",
            "https://www.google.com/maps/ms?msid=Fixture1&output=kml",
            "https://www.google.com/maps/vt?lyrs=m&x=1&y=2&z=3",
            "https://www.google.com/maps/api/staticmap?center=Fixture",
            "https://www.google.com/mapsfixture",
            upload("monitoring.csv"),
            "https://user:secret@www.youtube.com/watch?v=fixture1",
            "ftp://www.youtube.com/watch",
            "",
        ):
            with self.subTest(url=url):
                self.assertIsNone(formats.link_kind(url))


class FormatEvidenceTests(unittest.TestCase):
    def test_a_format_without_a_known_alias_keeps_its_label(self):
        row = {"format": "  Lab sheet  ", "url": ""}
        evidence = formats.format_evidence(row)
        self.assertEqual("Lab sheet", formats.display_format(evidence))

    def test_a_reading_can_confirm_the_suffix_instead_of_the_label(self):
        row = {"format": "CSV", "url": upload("survey.pdf")}
        evidence = formats.format_evidence(row, "PDF")
        self.assertEqual("PDF", formats.display_format(evidence))

    def test_each_source_is_kept_separately(self):
        self.assertEqual(
            formats.format_evidence(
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
            formats.format_evidence(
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
            formats.format_evidence(
                {"format": "CSV", "url": upload("measurements")}, "CSV"
            )["content"],
            "CSV",
        )

    def test_a_format_explanation_requires_two_different_known_signs(self):
        for declared, suffix in (
            ("", "zip"),
            ("CSV", "unknown"),
            ("CSV", "xlsx"),
            ("ZIP", "tar"),
            ("text/csv", "csv"),
        ):
            file = {"format": declared, "url": upload(f"data.{suffix}")}
            with self.subTest(file=file):
                evidence = formats.format_evidence(file)
                self.assertIsNone(formats.format_reason(evidence))

    def test_mime_type_is_never_read(self):
        value = formats.format_evidence(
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
                    formats.format_evidence(value, content)


if __name__ == "__main__":
    unittest.main()
