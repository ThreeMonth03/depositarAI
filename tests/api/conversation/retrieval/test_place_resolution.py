"""Check which places can be resolved from the question alone."""

import unittest

from depositarai.api.conversation.places.matching import resolve_area


class ColleagueSearchTests(unittest.TestCase):
    def test_foreign_topic_does_not_cancel_taiwan_county(self):
        self.assertEqual(
            ("prefer:10015", None, ()),
            resolve_area("找花蓮縣的日本旅客人數"),
        )
        for query in (
            "找花蓮縣（日本）的旅客人數",
            "找花蓮縣和日本的旅客人數",
        ):
            with self.subTest(query=query):
                self.assertEqual((None, None, ()), resolve_area(query))

    def test_simplified_district_is_not_widened_to_its_city(self):
        self.assertEqual(
            resolve_area("查新北市坪林區的觀測資料"),
            resolve_area("查新北市坪林区的觀測資料"),
        )
        self.assertEqual(
            ("prefer:65000200", None, ()),
            resolve_area("查新北市坪林区的觀測資料"),
        )

    def test_english_nearby_accepts_the_same_county_as_plain_search(self):
        self.assertEqual(
            ("near:10015", None, ()),
            resolve_area("Find rainfall near Hualien County"),
        )

    def test_agency_name_does_not_override_explicit_city(self):
        self.assertEqual(
            ("prefer:63000", None, ()),
            resolve_area(
                "Find Taipei air quality data from the "
                "Central Weather Administration"
            ),
        )

    def test_parenthesized_format_does_not_cancel_explicit_taiwan_region(self):
        self.assertEqual(
            ("region:北部", None, ()),
            resolve_area("Find Northern Taiwan precipitation data (CSV)"),
        )

    def test_preference_resolves_only_plain_taiwan_areas(self):
        for query, expected in (
            ("查新北市坪林區的觀測資料", "prefer:65000200"),
            ("Find Hualien County precipitation data", "prefer:10015"),
            ("查日本和花蓮縣的降雨資料", None),
            ("查花蓮縣和臺東縣的降雨資料", None),
            ("查《花蓮縣河川資料》", None),
            ("查中正區的道路資料", None),
        ):
            with self.subTest(query=query):
                self.assertEqual((expected, None, ()), resolve_area(query))
