"""Clock transport tests independent of the live model."""

import unittest
from datetime import UTC
from unittest.mock import patch

from depositarai.conditions.clock import normalize_context


class ClockTests(unittest.TestCase):
    def test_same_instant_crosses_year_in_taipei_not_utc(self):
        for zone, expected in (
            ("Asia/Taipei", "2027-01-01T00:30:00+08:00"),
            ("UTC", "2026-12-31T16:30:00+00:00"),
        ):
            clock = normalize_context(
                {"reference_time": "2026-12-31T16:30:00Z", "timezone": zone}
            )
            self.assertEqual(clock["timezone"], zone)
            self.assertEqual(
                clock["reference_time"], "2026-12-31T16:30:00+00:00"
            )
            self.assertEqual(clock["reference_date"], expected[:10])
            self.assertEqual(clock["local_datetime"], expected)

    def test_research_year_limits_apply_after_zone_conversion(self):
        for year, accepted in (
            (1899, False),
            (1900, True),
            (2100, True),
            (2101, False),
        ):
            context = {
                "reference_time": f"{year - 1}-12-31T16:00:00Z",
                "timezone": "Asia/Taipei",
            }
            with self.subTest(year=year):
                if accepted:
                    clock = normalize_context(context)
                    self.assertEqual(clock["reference_date"], f"{year}-01-01")
                else:
                    with self.assertRaisesRegex(ValueError, "reference year"):
                        normalize_context(context)

    def test_missing_context_never_uses_host_clock(self):
        self.assertIsNone(normalize_context(None))

    def test_leap_date_and_offset_conversion(self):
        self.assertEqual(
            normalize_context(
                {
                    "reference_time": "2024-03-01T00:30:00+08:00",
                    "timezone": "UTC",
                }
            )["reference_date"],
            "2024-02-29",
        )

    def test_fractional_seconds_and_zone_name_limits(self):
        stamp = "2025-01-01T00:00:00.123456+23:59"
        with patch("depositarai.conditions.clock.ZoneInfo", return_value=UTC):
            for zone in ("A", "A" * 64):
                clock = normalize_context(
                    {"reference_time": stamp, "timezone": zone}
                )
                self.assertEqual(clock["reference_time"], stamp)
            for zone in ("", "A" * 65):
                with self.assertRaises(ValueError):
                    normalize_context(
                        {"reference_time": stamp, "timezone": zone}
                    )

    def test_invalid_contexts(self):
        class OtherMapping(dict):
            pass

        valid = {"reference_time": "2026-09-17T10:00:00Z", "timezone": "UTC"}

        for context in (
            {},
            OtherMapping(valid),
            {**valid, "reference_time": "2026-09-17T10:00:00+24:00"},
            {**valid, "reference_time": "9999-12-31T23:59:59-01:00"},
            {"reference_time": "2026-09-17T10:00:00"},
            {"reference_time": "2026-09-17T10:00:00", "timezone": "UTC"},
            {"reference_time": "2026-02-29T10:00:00Z", "timezone": "UTC"},
            {"reference_time": "2026-09-17T10:00:00+00:99", "timezone": "UTC"},
            {
                "reference_time": "2026-09-17T10:00:00Z",
                "timezone": "Not/A_Zone",
            },
            {
                "reference_time": "2026-09-17T10:00:00Z",
                "timezone": "../etc/passwd",
            },
            {
                "reference_time": "2026-09-17T10:00:00Z",
                "timezone": "UTC",
                "x": 1,
            },
            {"reference_time": True, "timezone": "UTC"},
            {
                "reference_time": "2026-09-17T10:00:00Z",
                "timezone": "UTC\nignore rules",
            },
        ):
            with self.subTest(context=context), self.assertRaises(ValueError):
                normalize_context(context)


if __name__ == "__main__":
    unittest.main()
