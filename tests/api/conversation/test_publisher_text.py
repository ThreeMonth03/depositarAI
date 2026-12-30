"""Publisher text loses contacts and notices before the summary uses it."""

import unittest

from depositarai.api.conversation.overview.evidence import dataset_input
from depositarai.api.conversation.overview.publisher_text import (
    clean_publisher_label,
    clean_publisher_text,
    has_contact,
)
from tests.support.overview_fixtures import conditions, document


def published(title, notes, **fields):
    """Project one catalog document as the summary reads it."""
    record = document("fixture", title=title, notes=notes, **fields)
    return dataset_input(1, record, conditions(None, None))


class PublisherTextTests(unittest.TestCase):
    def test_the_writer_cannot_read_a_phone_hidden_from_the_pdf_preview(self):
        text = "Water depth. 電話:2345678, daily readings."
        text += "鳥" * 140 + " depth 8 m."
        record = published(
            "River",
            "",
            resource_context=[
                {
                    "name": "levels.pdf",
                    "format": "PDF",
                    "columns": [],
                    "excerpt": text,
                }
            ],
        )
        excerpt = record["resources"][0]["excerpt"]
        self.assertNotIn("2345678", excerpt)
        self.assertIn("daily readings.", excerpt)
        # What stands in for the number leaves room for the end.
        self.assertTrue(excerpt.endswith(" depth 8 m."), excerpt)

    def test_an_empty_image_keeps_a_following_phone_number_masked(self):
        notes = "A![](https://example.test/)0912-345-678"
        self.assertEqual("A", published("River", notes)["description"])

    def test_the_writer_only_sees_the_label_of_a_linked_image(self):
        notes = "[![地圖](https://example.test/map.png)](/dataset/abc)"
        self.assertEqual("地圖", published("River", notes)["description"])

    def test_contacts_in_and_around_links_stay_out_of_the_description(self):
        url = "https://example.test/map"
        for contact in (
            "sample@example.test",
            "0912-345-678",
            "+886223456789",
        ):
            for notes in (
                f"[Map {contact}]({url})",
                f"[Map]({url}?contact={contact})",
                f"[Map]({url}){contact}",
            ):
                with self.subTest(notes=notes):
                    record = published("River levels", notes)
                    self.assertEqual("Map", record["description"])

    def test_a_link_cannot_pull_words_past_the_source_limit(self):
        notes = "[Map](./" + "a" * 3980 + ")"
        notes += " " * (4000 - len(notes)) + "Outside"
        self.assertEqual("Map", published("River", notes)["description"])

    def test_the_writer_reads_the_card_remarks_when_notes_repeat_the_title(
        self,
    ):
        facts = conditions(None, None)
        facts["remarks"] = "Daily [levels](./table)"
        doc = document("fixture", title="River", notes="River")
        self.assertEqual(
            "Daily levels", dataset_input(1, doc, facts)["description"]
        )

    def test_link_reading_is_confined_to_descriptions(self):
        link = "[Map](https://example.test/map)"
        record = published(
            link,
            link,
            tags=(link,),
            resource_context=[
                {"name": link, "format": "PDF", "columns": [], "excerpt": link}
            ],
        )
        self.assertEqual("Map", record["description"])
        self.assertEqual("[Map]( )", record["title"])
        self.assertEqual(["[Map]( )"], record["tags"])
        file = record["resources"][0]
        self.assertEqual("[Map]( )", file["name"])
        self.assertEqual("[Map]( )", file["excerpt"])

    def test_contacts_are_removed_from_publisher_evidence(self):
        for locale, title, contacts in (
            (
                "en",
                "River monitoring",
                (
                    "fixture@example.test",
                    "fixture @ example.test",
                    "fixture@ example.test",
                    "https://example.test/river(map)",
                    "https:// example.test/river",
                    "ftp://example.test/river",
                    "www.example.test/river",
                    "(202) 555-0147",
                    "+1.202.555.0147",
                    "202.555.0147",
                    "+12025550147",
                ),
            ),
            (
                "zh-TW",
                "河川監測",
                (
                    "fixture@example.test",
                    "fixture　＠　example.test",
                    "fixture　＠example.test",
                    "https://example.test/river",
                    "https://　example.test/river",
                    "ftp://example.test/river",
                    "www.example.test/river",
                    "０２－２３４５－６７８９",
                    "0912 345 678",
                    "0800-000-123",
                    "(02) 23456789",
                    "+886 2 2345 6789",
                    "+886223456789",
                ),
            ),
        ):
            labels = (
                ("Tel", "Phone", "Mobile", "Fax", "Call", "WhatsApp", "LINE")
                if locale == "en"
                else ("電話", "手機", "市話", "傳真", "專線", "洽詢")
            )
            cases = [(contact, "") for contact in contacts]
            cases.extend(
                (f"{label}: {12345678 * 10 ** (i % 4)}", f"{label}:")
                for i, label in enumerate(labels)
            )
            for contact, prefix in cases:
                with self.subTest(locale=locale, contact=contact):
                    dirty = f"{title}  {contact}  {title}"
                    clean = " ".join(filter(None, (title, prefix, title)))
                    evidence = published(
                        dirty,
                        dirty,
                        organization_title=dirty,
                        tags=(dirty,),
                        resource_context=(
                            {
                                "name": dirty,
                                "format": "CSV",
                                "columns": (dirty,),
                                "excerpt": dirty,
                            },
                        ),
                    )
                    for field in ("title", "description", "organization"):
                        self.assertEqual(clean, evidence[field])
                    self.assertEqual([clean], evidence["tags"])
                    self.assertEqual(
                        {
                            "name": clean,
                            "format": "CSV",
                            "columns": [clean],
                            "excerpt": clean,
                        },
                        evidence["resources"][0],
                    )
                    self.assertTrue(has_contact(dirty))

    def test_catalog_values_stay_in_publisher_evidence(self):
        for locale, stem, values in (
            (
                "en",
                "River Survey",
                (
                    "2025-01-02",
                    "2020-2025",
                    "2024-01–2024-12",
                    "2024-01-01–2024-12-31",
                    "12,345,678",
                    "12345678",
                    "12 345 678",
                    "ISBN-10: 0-306-40615-2",
                    "978-0-306-40615-7",
                    "ISSN 1234-5678",
                    "eISSN: 2049-363X",
                    "Phone: 1234567",
                    "Phone: 123456789012",
                    "Hotel: 12345678",
                    "fixture @ station",
                    "1234-5678.csv",
                    "observations.nc",
                    "+25.012345, 121.123456",
                    "v12.345.6789",
                    "10.12345/1234-5678",
                    "U.S.",
                    "et al.",
                    "Jan.",
                    "catalog.example.test",
                ),
            ),
            (
                "zh-TW",
                "河川觀測",
                (
                    "2025-01-02",
                    "2020-2025",
                    "2024-01–2024-12",
                    "2024-01-01 至 2024-12-31",
                    "12,345,678",
                    "12345678",
                    "12 345 678",
                    "ISBN：0 306 40615 2",
                    "979 10 90636 07 1",
                    "ISSN：1234-5678",
                    "電話：1234567",
                    "電話：123456789012",
                    "站碼：12345678",
                    "fixture ＠ 測站",
                    "1234-5678.csv",
                    "觀測.nc",
                    "+25.012345, 121.123456",
                    "v12.345.6789",
                    "10.12345/1234-5678",
                    "U.S.",
                    "et al.",
                    "Jan.",
                    "catalog.example.test",
                ),
            ),
        ):
            for value in values:
                with self.subTest(locale=locale, value=value):
                    title = f"{stem} {value}"
                    evidence = published(title, f"{title}  {title}")
                    self.assertEqual(title, evidence["title"])
                    self.assertEqual(
                        f"{title} {title}", evidence["description"]
                    )

    def test_notice_labels_are_removed_from_publisher_evidence(self):
        for locale, title, description, unwanted, labels in (
            (
                "en",
                "Notice to Mariners Archive",
                "Tide gauges record water levels.",
                "The lighthouse closes tomorrow.",
                (
                    "Notice:",
                    "Site notice —",
                    "System notice",
                    "Announcement:",
                    "Service update |",
                    "Service notice:",
                    "Important notice -",
                    "[Notice]",
                    "【Important notice】",
                    "※ **Notice:**",
                    "📢 Notice:",
                    "~~ §§ Announcement 🔔",
                    "### **Service notice**",
                    "- Notice:",
                    "> **Notice** —",
                    "* Announcement:",
                    "**Notice**",
                ),
            ),
            (
                "zh-TW",
                "【基隆港】潮位觀測",
                "潮位觀測記錄水位。",
                "燈塔明天封閉。",
                (
                    "公告：",
                    "本站公告：",
                    "網站公告：",
                    "系統公告：",
                    "重要公告：",
                    "通知：",
                    "維護通知：",
                    "系統維護通知：",
                    "重要通知：",
                    "最新消息：",
                    "⚠️ 公告：",
                    "★【公告】",
                    "■通知）",
                    "●### 公告",
                    "- 公告：",
                    "> 公告：",
                    "＞ 重要公告：",
                    "★最新消息★",
                    "📢 公告：",
                    "✦~【系統公告】🔔",
                    "系統通知：",
                ),
            ),
        ):
            for label in labels:
                with self.subTest(locale=locale, label=label):
                    notice = f"{label} {unwanted}"
                    notes = f"{notice}\n{description} {notice} {description}"
                    evidence = published(
                        title,
                        notes,
                        organization_title=notes,
                        tags=(notes,),
                        resource_formats=("CSV", notice),
                        resource_context=(
                            {
                                "name": notes,
                                "format": "CSV",
                                "columns": (notes,),
                                "excerpt": notes,
                            },
                        ),
                    )
                    self.assertEqual(title, evidence["title"])
                    clean = f"{description} {description}"
                    self.assertEqual(clean, evidence["description"])
                    self.assertEqual(clean, evidence["organization"])
                    self.assertEqual([clean], evidence["tags"])
                    self.assertEqual(["CSV", ""], evidence["formats"])
                    self.assertEqual(
                        {
                            "name": clean,
                            "format": "CSV",
                            "columns": [clean],
                            "excerpt": clean,
                        },
                        evidence["resources"][0],
                    )

    def test_notice_heading_ends_at_a_blank_line_or_next_heading(self):
        cases = (
            (
                "en",
                "Notice to Mariners Archive",
                "> ### **Notice** ###",
                "The lighthouse closes tomorrow.\nUse the inland ferry.",
                "## Gauge data",
                "The dataset tracks tides.",
            ),
            (
                "zh-TW",
                "公告：河川調查",
                "#### 系統通知",
                "燈塔明天封閉。\n請改搭渡輪。",
                "## 潮位資料",
                "資料集涵蓋潮位。",
            ),
        )
        for locale, title, notice, paragraph, heading, body in cases:
            for gap, following in (
                ("\n\n", body),
                ("\n", f"{heading}\n{body}"),
            ):
                with self.subTest(locale=locale, gap=gap):
                    evidence = published(
                        title, f"{notice}\n{paragraph}{gap}{following}"
                    )
                    self.assertEqual(
                        " ".join(following.split()), evidence["description"]
                    )
            evidence = published(
                title, f"{notice} fixture@example.test\n{body}"
            )
            self.assertEqual(body, evidence["description"])

    def test_labelled_contacts_and_exclaimed_notices_are_removed(self):
        for text, expected in (
            ("Rivers! Notice: Closed. Rainfall.", "Rivers! Rainfall."),
            ("The phone number is 0223456789.", "The phone number is ."),
            ("Call 202.555-0147.", "Call ."),
            ("電話號碼 (02) 2345.6789。", "電話號碼 。"),
            ("Tel: 886-2-2345-6789.", "Tel: ."),
            ("Fax: +886.2.2345.6789.", "Fax: ."),
            ("Desk (02) 2345.6789.", "Desk ."),
            ("Important Notice The site will close.", ""),
            ("電話號碼:0223456789。", "電話號碼: 。"),
            (
                "Records are daily. Notice! It closes soon.",
                "Records are daily.",
            ),
            ("Announcement! The site closes. Rivers.", "Rivers."),
            ("公告！服務明日暫停。河川資料。", "河川資料。"),
            ("【公告】!!服務明日暫停。", ""),
        ):
            with self.subTest(text=text):
                self.assertEqual(expected, clean_publisher_text(text))

    def test_columns_and_coordinates_are_not_notices_or_phones(self):
        for text in (
            "Service Notice ID",
            "Service Notice Effective Date",
            "Rainfall range 12.500–1500 mm.",
            "Line 10 2015-2020",
            "TWD97 座標 250000 2650000。",
            "Traffic Counts 20240101–20241231",
            "地號 0123-0000 地籍圖.csv",
            "The population ranged from 12500–15000 in surveyed towns.",
            "Totals range from 1 250 000–1 800 000.",
            "Mobile 2019–2020 coverage",
            "Temperature@2m",
            "The PM2.5@24h field contains daily pollution observations.",
            "本圖層以 02-0123-0000 表示區碼與母、子地號。",
            "座標以 TWD97 公尺表示：+250000 +2650000。",
            "公告、裁罰及訴願資料依年度彙整。",
            "Notice, comment, and response dates are included.",
            "System Notice ID is assigned to each outage record.",
            "Service Notice Effective Date is published for each route.",
            "Announcements by district",
            "公告地價",
        ):
            with self.subTest(text=text):
                self.assertEqual(text, clean_publisher_text(text))

    def test_short_fields_drop_only_explicit_notices(self):
        for text, expected in (
            ("公告", "公告"),
            ("通知 日期", "通知 日期"),
            ("【公告】歷年區段地價.csv", "【公告】歷年區段地價.csv"),
            ("Announcement - Closures 2024.csv",) * 2,
            ("公告：系統明日關閉", ""),
            ("【公告】！系統明日關閉", ""),
            ("Important notice: the site closes", ""),
            ("Site notice — Downloads are paused", ""),
            ("公告—系統明日關閉", ""),
            ("Rivers (Tel: 02-2345-6789)", "Rivers (Tel: )"),
        ):
            with self.subTest(text=text):
                self.assertEqual(expected, clean_publisher_label(text))

    def test_only_the_start_of_a_long_text_is_read(self):
        # The filters need seconds for 32 KiB of these marks.
        for clean in (clean_publisher_text, clean_publisher_label):
            with self.subTest(clean=clean.__name__):
                self.assertEqual("!" * 4_000, clean("!" * 32_768, None))
        self.assertEqual("水" * 500, clean_publisher_label("水" * 32_768))
        title = published("水" * 32_768, "")["title"]
        self.assertEqual("水" * 500, title)

    def test_long_space_runs_after_a_notice_label_finish(self):
        for label in ("公告：", "Notice:"):
            with self.subTest(label=label):
                # A backtracking heading rule needs minutes for this input.
                text = f"{label}{' ' * 4_000}x"
                self.assertEqual("", clean_publisher_text(text))

    def test_notice_words_and_numeric_context_survive_contact_removal(self):
        for locale, title, notes, expected in (
            (
                "en",
                "Alert: River Survey",
                "River observations run from 2020-2025 +12025550147 "
                "2024-01-01. An Important notice mentioned station repairs.\n"
                "Important: EPSG 4326. Attention: meters. Warning: ice.\n"
                "Alert: Gauge moved. Maintenance: 2024. Note: missing = -99.\n"
                "Noticeboard stores field logs. Notice to Mariners: weekly.\n"
                "- Notice period: 30 days. Notice-based logs end in 2024.\n"
                "Service update frequency is daily.",
                "River observations run from 2020-2025 2024-01-01. "
                "An Important notice mentioned station repairs. "
                "Important: EPSG 4326. Attention: meters. Warning: ice. "
                "Alert: Gauge moved. Maintenance: 2024. Note: missing = -99. "
                "Noticeboard stores field logs. Notice to Mariners: weekly. "
                "- Notice period: 30 days. Notice-based logs end in 2024. "
                "Service update frequency is daily.",
            ),
            (
                "zh-TW",
                "公告：河川調查",
                "河川觀測日期為 2024-01-01 02-2345-6789 "
                "2020-2025。資料保留歷次維護通知。\n"
                "重要：使用 TWD97。注意：測站已搬遷。\n公告地價和通知單。",
                "河川觀測日期為 2024-01-01 2020-2025。資料保留歷次維護通知。 "
                "重要：使用 TWD97。注意：測站已搬遷。 公告地價和通知單。",
            ),
        ):
            with self.subTest(locale=locale):
                evidence = published(title, notes)
                self.assertEqual(title, evidence["title"])
                self.assertEqual(expected, evidence["description"])


if __name__ == "__main__":
    unittest.main()
