"""Check contact and identity masking in questions and filters."""

import string
import unittest
from datetime import date, timedelta
from itertools import product

from hypothesis import given
from hypothesis import strategies as st

from depositarai.api.retrieval.schemas import CatalogCondition, Conditions
from depositarai.http_server.app_events import (
    TurnEvent,
    redact,
)

from .fixtures import QUESTION, REQUEST_ID, SESSION_ID

# What people type or paste into a number: spaces, one of them full-width,
# and characters that nobody sees. A national ID can also have dashes.
SPACES = " \u00a0\u3000\u200b"
LETTER = st.sampled_from(string.ascii_letters)
EIGHT_DIGITS = st.integers(0, 10**8 - 1).map("{:08}".format) | st.dates(
    date(1900, 1, 1)
).map("{:%Y%m%d}".format)


def _id_number(second: str, separators: str):
    gap = st.text(separators, max_size=2)
    parts = LETTER, gap, st.sampled_from(second), gap, EIGHT_DIGITS
    return st.tuples(*parts).map("".join)


ID_NUMBERS = _id_number("1289", SPACES + "-–−") | _id_number(
    "ABCDabcd", SPACES
)
DAYS = [date(2024, 1, 1) + timedelta(day) for day in range(366)]
FULL_WIDTH = {code: code + 0xFEE0 for code in range(0x21, 0x7F)}
PROSE = st.text("請查證號在資料 ", max_size=5)


class AppEventTests(unittest.TestCase):
    def test_pasted_address_is_masked(self):
        address = QUESTION.split()[-1].replace("@", "\u200b@")
        pasted = "氣候資料 " + address.replace("example", "exam\u00adple")
        self.assertEqual(redact(pasted), "氣候資料 [EMAIL]")

    def test_separated_contacts_and_public_numbers(self):
        for value, expected in (
            ("身分證 A1 2345 6789", "身分證 [TAIWAN_ID]"),
            ("Q8-1-2-3-4-5-6-7-8", "[TAIWAN_ID]"),
            ("AB 12-34 56-78", "[TAIWAN_ID]"),
            ("Tel 0912/000/000", "Tel [PHONE]"),
            ("(02)/0000/0000", "[PHONE]"),
            ("+886/912/000/000", "[PHONE]"),
        ):
            with self.subTest(value=value):
                self.assertEqual(redact(value), expected)
        for value in (
            "2024/01/01",
            "01/02/2024",
            "2023/12-2024/02",
            "2024-01-01",
            "2024-01-01T12:30:00Z",
            "dataset-1234567890",
            "map-Q8123456780",
            "23.456789, 121.234567",
            "NT$1,234,567",
            "in 20240101",
            "v1.2.3",
            "version 2024/01/02",
        ):
            with self.subTest(value=value):
                self.assertEqual(redact(value), value)

    def test_masked_patterns_and_plain_dates(self):
        cases = (
            ("測試ｆｉｘｔｕｒｅ＠example.test地址", "測試[EMAIL]地址"),
            ("身分證ａ１２３４５６７８９。", "身分證[TAIWAN_ID]。"),
            ("手機0912-000-000。", "手機[PHONE]。"),
            ("電話（０２） 0000-0000", "電話[PHONE]"),
            ("備用 +886 (0) 912 000 000", "備用 [PHONE]"),
            ("海外 +1 (202) 555-0100", "海外 [PHONE]"),
            ("馬祖 0836-00000", "馬祖 [PHONE]"),
            ("免付費 0809-000-000", "免付費 [PHONE]"),
            ("馬祖 (0836)00000", "馬祖 [PHONE]"),
            ("免付費 (0809) 000-000", "免付費 [PHONE]"),
            ("手機 (0912) 000-000", "手機 [PHONE]"),
            # The privacy page warns of a number without its area code.
            ("電話 0000-0000", "電話 0000-0000"),
            ("2024-05-06 CSV", "2024-05-06 CSV"),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(redact(value), expected)

    def test_all_contacts_disappear_even_when_matches_overlap(self):
        values = (
            "a@例子.台灣",
            "b@example.test",
            "ｃ＠例子。台灣",
            "Q8 12345678",
            "X B12345678",
            "Q-812345678",
            "0912–000–000",
            "0912−000−000",
            "0912—000—000",
            "Q812345678@example.test",
            "0912-000-000@例子.台灣",
        )
        masked = redact("、".join(values))
        for value in values:
            self.assertNotIn(value, masked)
        self.assertEqual(
            masked.split("、"),
            ["[EMAIL]"] * 3
            + ["[TAIWAN_ID]"] * 3
            + ["[PHONE]"] * 3
            + ["[EMAIL]"] * 2,
        )

    def test_dates_coordinates_and_codes_outside_id_shapes(self):
        text = (
            "2024-05-06 2024/05/06 20240506 25.0330, 121.5654 "
            "24.123456, 120.123456 測站 Q712345678 AB1234567 "
            "dataset-AB123456789 12345678-1234-4321-abcd-123456789012 "
            "2024-02-29 2023–2024 23.456789, 121.234567"
        )
        self.assertEqual(redact(text), text)
        for phrase in (
            "air quality from 20240101 to 20241231 CSV",
            "rainfall in 20240101",
            "A 20240229",
            "2024-01-01 20241231",
        ):
            self.assertEqual(redact(phrase), phrase)
        for number in ("AB20240229", "AB 20240229", "AB20240230"):
            self.assertEqual(redact(number), "[TAIWAN_ID]")
        self.assertEqual(redact("測站 AB12345678"), "測站 [TAIWAN_ID]")

    @given(before=PROSE, number=ID_NUMBERS, after=PROSE, wide=st.booleans())
    def test_no_id_number_survives_in_a_sentence(
        self, before, number, after, wide
    ):
        """In every form that people type, also with a mistyped check digit."""
        if wide:
            number = number.translate(FULL_WIDTH)
        self.assertEqual(
            f"{before}[TAIWAN_ID]{after}", redact(before + number + after)
        )

    def test_every_id_number_is_masked_and_every_date_stays(self):
        prefixes = [a + b for a in string.ascii_uppercase for b in "1289ABCD"]
        masked = ["[TAIWAN_ID]"] * len(prefixes)
        for day in DAYS:
            digits = f"{day:%Y%m%d}"
            numbers = "、".join(prefix + digits for prefix in prefixes)
            self.assertEqual(redact(numbers).split("、"), masked, day)
            dates = f"{digits} {day} {day:%Y/%m/%d}"
            self.assertEqual(redact(dates), dates)

    def test_a_period_after_a_station_code_stays(self):
        for period in ("2024-01-01", "2024 01 01", "2019-2020", "2019 2020"):
            for code in ("A1", "Q1", "測站 b2", "T1-"):
                text = f"{code} {period} 水溫"
                self.assertEqual(redact(text), text)
        for number in ("A1 2345 6789", "A1 2020 6789", "A-1-2024-1111"):
            self.assertEqual(redact(number), "[TAIWAN_ID]")

    def test_every_phone_number_is_masked_after_a_date(self):
        phones = (
            "0912-000-000",
            "0912 000 000",
            "0912.000.000",
            "049-000-0000",
            "0800-000-000",
            "202-555-0100",
        )
        for day, style, phone in product(
            DAYS, ("%Y-%m-%d ", "%Y/%m/%d ", "%Y-%m ", "%m/%d "), phones
        ):
            text = f"{day:{style}}{phone}"
            before, mask, after = redact(text).partition("[PHONE]")
            # The mask may cover the day, but no digit of the number stays.
            self.assertEqual((mask, after), ("[PHONE]", ""), text)
            self.assertTrue(f"{day:{style}}".startswith(before), text)
        self.assertEqual(redact("+81 3 0000 0000 0912-000-000"), "[PHONE]")

    def test_residence_numbers_use_the_same_boundaries_as_national_ids(self):
        for number in (
            "Q812345678",
            "Q820240101",
            "z900012345",
            "XB12345678",
            "yd00012345",
        ):
            with self.subTest(number=number):
                self.assertEqual(
                    redact(f"查{number}資料"), "查[TAIWAN_ID]資料"
                )
                for code in (f"X{number}", f"{number}7", f"{number}a"):
                    self.assertEqual(redact(code), code)
        self.assertEqual(
            redact("ｑ８１２３４５６７８、Ｘｂ１２３４５６７８"),
            "[TAIWAN_ID]、[TAIWAN_ID]",
        )
        for code in (
            "測站 Q712345678",
            "網格 XB1234567",
            "圖幅 XB-12345678",
            "資料集 map-Q8123456780",
        ):
            self.assertEqual(redact(code), code)

    def test_residence_numbers_in_questions_and_filters(self):
        question = "查Q812345678的資料"
        event = TurnEvent(
            REQUEST_ID, SESSION_ID, question, log_without_question=False
        )
        event.applied_conditions = Conditions.model_construct(
            publisher=CatalogCondition.model_construct(include=["XB12345678"])
        )
        event.dataset_ids = ["XB12345678"]
        for keep_raw in (False, True):
            row = event.fields(keep_raw)
            self.assertEqual(row["question_analysis"], "查[TAIWAN_ID]的資料")
            self.assertEqual(
                row["applied_conditions"]["publisher"]["include"],
                ["[TAIWAN_ID]"],
            )
            self.assertEqual(row["dataset_ids"], ["XB12345678"])
            self.assertEqual(
                row.get("question_raw"), question if keep_raw else None
            )
