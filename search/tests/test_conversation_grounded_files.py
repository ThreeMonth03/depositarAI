"""Exercise grounding and disclosure through the conversation endpoint."""

import pytest

from search.api.conversation.notices import omitted_notice
from search.tests.conversation_test_support import (
    ConversationHTTPCase,
    slot_replies,
)

pytestmark = pytest.mark.image


def group(*included, exclude=(), mode="any"):
    return {"mode": mode, "include": list(included), "exclude": list(exclude)}


def edit(*included, exclude=(), mode="any"):
    return {
        "include": {"mode": mode, "values": list(included)}
        if included
        else "keep",
        "exclude": list(exclude) or "keep",
    }


class GroundedFileTurns(ConversationHTTPCase):
    def check(self, query, field, operand, expected, *, names=(), prior=None):
        topic = "estuary salinity"
        self.use_model_output(
            **{
                "action": "refine",
                "topic": None,
                field: operand,
                "decisions": {
                    "format": {
                        "source": "turn",
                        "operation": "set",
                        "text": query,
                    }
                },
            }
        )
        value = self.send(
            query=query, state={"topic": topic, **(prior or {})}
        ).json()
        self.assertEqual("ok", value["status"], value)
        actual = value["state"][field]
        if expected:
            self.assertEqual(expected["mode"], actual["mode"])
            for key in ("include", "exclude"):
                self.assertCountEqual(expected[key], actual[key])
        else:
            self.assertIsNone(actual)
        for name in names:
            self.assertIn(name, " ".join(value["notices"]))

    @slot_replies("include_add", "exclude")
    def test_each_format_member_is_grounded_independently(self):
        self.check(
            "Include JPEG, leave out PNG",
            "formats",
            edit("JPEG", exclude=("PNG", "ODS")),
            group("JPEG", exclude=("PNG",)),
        )

    @slot_replies("include_only", "exclude")
    def test_unwritten_inclusion_is_rejected_beside_grounded_members(self):
        self.check(
            "只要 XLSX，不要 PDF",
            "formats",
            edit("XLSX", "GIF", exclude=("PDF",)),
            group("XLSX", exclude=("PDF",)),
        )

    @slot_replies("exclude", "exclude", "exclude")
    def test_oxford_comma_continues_the_excluded_list(self):
        self.check(
            "No DOCX, ODS, or JPEG files",
            "formats",
            edit(exclude=("DOCX",)),
            group(exclude=("DOCX", "ODS", "JPEG")),
        )

    @slot_replies(
        "include_only",
        variants={
            ("PDF", "CSV"): (
                "include_only",
                "include_add",
            )
        },
    )
    def test_inverted_exception_is_disclosed(self):
        for phrase, proposed, expected, names in (
            ("不需要 PDF 以外的格式", edit("PDF"), group("PDF"), ()),
            ("PDF 以外都可以", edit("PDF"), None, ("PDF",)),
            (
                "other than PDF, CSV is fine",
                edit("CSV", "PDF"),
                group("CSV"),
                ("PDF",),
            ),
        ):
            with self.subTest(phrase=phrase):
                self.check(phrase, "formats", proposed, expected, names=names)

    @slot_replies("withdraw")
    def test_named_format_withdrawal_preserves_siblings(self):
        self.check(
            "Undo my TIFF filter",
            "formats",
            "keep",
            group("TSV", exclude=("PDF",)),
            prior={"formats": group("TIFF", "TSV", exclude=("PDF",))},
        )

    def test_suffix_list_preserves_middle_member(self):
        self.check(
            "不要 .dat、.xyz 或 .log 副檔名",
            "extensions",
            edit(exclude=("log",)),
            group(exclude=("dat", "xyz", "log")),
        )

    @slot_replies(
        "include_add",
        "include_add",
        "include_add",
        "include_add",
        "not_condition",
    )
    def test_suffix_overflow_discloses_the_omitted_member(self):
        query = "file extensions .dat or .grd or .raw or .bin or .aux"
        self.use_model_output(
            topic="estuary salinity",
            extensions=edit("dat", "grd", "raw", "bin"),
            decisions={
                "format": {"source": "turn", "operation": "set", "text": query}
            },
        )
        value = self.send(query=f"estuary salinity; {query}").json()
        self.assertEqual("ok", value["status"], value)
        self.assertEqual(
            group("dat", "grd", "raw", "bin"), value["state"]["extensions"]
        )
        self.assertIn(".aux", " ".join(value["notices"]))

    @slot_replies("include_only")
    def test_filter_wrapper_is_an_initial_browse(self):
        for query, name in (
            ("Could you restrict the file format to GeoPackage?", "GPKG"),
            ("只提供下載格式為 GeoJSON 的資料", "GEOJSON"),
        ):
            with self.subTest(query=query):
                self.use_model_output(topic=name, formats=edit(name))
                value = self.send(query=query).json()
                self.assertEqual("ok", value["status"], value)
                self.assertTrue(value["state"]["browse"])
                self.assertEqual(group(name), value["state"]["formats"])

    @slot_replies("include_only")
    def test_generic_negation_confirms_exclusive_format(self):
        for query, topic, name, quote in (
            (
                "雨量站資料，只要 CSV 不要其他格式，也不需要轉檔",
                "雨量站",
                "CSV",
                "只要 CSV",
            ),
            (
                "Only KML files of the trails, "
                "no other formats and no conversion.",
                "trails",
                "KML",
                "Only KML",
            ),
            (
                "Bicycle route maps, only GeoJSON without other formats",
                "Bicycle route maps",
                "GEOJSON",
                "only GeoJSON",
            ),
        ):
            with self.subTest(query=query):
                self.use_model_output(
                    topic=topic,
                    formats=edit(name),
                    decisions={
                        "format": {
                            "source": "turn",
                            "operation": "set",
                            "text": quote,
                        }
                    },
                )
                value = self.send(query=query).json()
                self.assertEqual(value["status"], "ok", value)
                self.assertEqual(value["state"]["formats"], group(name))
                self.assertEqual(value["notices"], [])

    @slot_replies("include_only")
    def test_complement_negation_leaves_the_named_format_in_scope(self):
        query = "除了 ODS 以外的下載類型都不需要"
        self.use_model_output(action="refine", topic=None, formats=edit("ODS"))
        result = self.send(query=query, state={"topic": "物候紀錄"}).json()
        self.assertEqual(group("ODS"), result["state"]["formats"])
        self.assertEqual([], result["notices"])

    @slot_replies(
        "subject",
        variants={
            ("TIFF", "JPEG"): (
                "subject",
                "subject",
            )
        },
    )
    def test_format_subject_does_not_create_an_operand_or_notice(self):
        for query, topic, name in (
            ("我想要 XML 驗證程式", "XML 驗證程式", "XML"),
            (
                "Find a converter from TIFF to JPEG",
                "converter from TIFF to JPEG",
                "JPEG",
            ),
        ):
            with self.subTest(query=query):
                self.use_model_output(topic=topic, formats=edit(name))
                result = self.send(query=query).json()
                self.assertEqual(topic, result["state"]["topic"])
                self.assertIsNone(result["state"]["formats"])
                self.assertEqual([], result["notices"])

    def test_format_notice_uses_display_name_and_one_terminal_mark(self):
        notice = omitted_notice(["GEOJSON。。", "排除 GEOTIFF.!"])
        self.assertEqual(notice, "未套用的條件：GeoJSON、排除 GeoTIFF。")
