"""Strict catalog metadata, query identity and server-owned result cards."""

import copy
import hashlib
import json
import math
import subprocess
import sys
import unittest
import urllib.parse
from unittest.mock import Mock, patch

from hypothesis import assume, example, given
from hypothesis import strategies as st

from depositarai.api.retrieval import results
from depositarai.api.retrieval.index import code_area_members
from depositarai.api.retrieval.relevance import (
    relevance_cutoff,
    valid_relevance_prefix,
)
from depositarai.api.retrieval.results import (
    MAX_SNIPPET_CHARS,
    TOP_K,
    ResultError,
    ValidatedSearch,
)
from depositarai.api.retrieval.schemas import Card
from depositarai.api.shared.catalog_limits import MAX_RETRIEVED
from depositarai.catalog.errors import UnsafeQueryError
from depositarai.catalog.metadata import STRING_LIMITS
from depositarai.catalog.query import normalize_query
from depositarai.operations.shared.paths import repository_root
from depositarai.website_backend.public_models import PublicCard
from tests.support.dataset_fixtures import IDS, formats, report, result


class RetrievalResultTests(unittest.TestCase):
    def test_relevance_boundaries_with_and_without_the_pool_cutoff(self):
        # A pool can contain a better score than the cards that survived.
        self.assertEqual(-10, relevance_cutoff(-3))
        self.assertEqual(-4, relevance_cutoff(4))
        for scores, count, cutoff, valid in (
            ([], 0, None, True),
            ([-10.01], 0, None, True),
            ([-10.0], 0, None, False),
            ([-18.0], 1, None, True),
            ([4.0], None, None, False),
            ([4.0], -1, None, False),
            ([4.0], 2, None, False),
            ([4.0, -4.0], 2, None, True),
            ([4.0, -4.01], 2, None, False),
            ([4.0, 3.0, 0.0, 1.0], 3, None, False),
            ([4.0, 0.0, -1.0, 0.0], 2, None, False),
            ([-18.0, 4.0, -4.0], 2, None, True),
            ([-18.0, 4.0, -4.0], 2, -4.0, False),
            ([-18.0, 4.0, -4.0], 3, -4.0, True),
            ([4.0, 0.0], 1, 1.0, True),
            ([4.0, 0.0], 2, 1.0, False),
        ):
            with self.subTest(scores=scores, count=count, cutoff=cutoff):
                self.assertEqual(
                    valid, valid_relevance_prefix(scores, count, cutoff)
                )

    def test_only_runs_of_spaced_single_han_join(self):
        for raw, expected in (
            ("河 川 水 質", "河川水質"),
            ("GIS 河　川  水 質 2024", "GIS 河川水質 2024"),
            ("海 岸", "海岸"),
            ("找 自 2022 年", "找 自 2022 年"),
            ("河 川 水，年 月 日", "河川水 年月日"),
            ("臺 北 市 資料", "臺北市 資料"),
            ("河川 水質", "河川 水質"),
            ("A B 1 2 か な 한 글", "A B 1 2 か な 한 글"),
            ("水-質", "水質"),
            ("水、土、河 資料", "水土河 資料"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(expected, normalize_query(raw))
                self.assertEqual(expected, normalize_query(expected))
        self.assertEqual("河川", normalize_query("河，川"))

    @given(
        text=st.lists(
            st.sampled_from(
                [*'水質土 -、，()A1"\u3000ㄱㅏ각', "ㄱ\u200dㅏ", "ᄀ\u200cᅡ"]
            ),
            min_size=1,
            max_size=12,
        ).map("".join)
    )
    @example(text="ㄱ\u200dㅏ")
    def test_a_query_that_is_normalized_twice_stays_the_same(self, text):
        assume(text.strip(' -、，()"\u3000'))
        once = normalize_query(text)
        self.assertEqual(once, normalize_query(once))

    def test_marks_without_words_cannot_supply_a_literal_search(self):
        for text in ("☀️", "\u0301", "…️"):
            with (
                self.subTest(text=text),
                self.assertRaises(UnsafeQueryError),
            ):
                normalize_query(text)
        self.assertEqual("河川水質", normalize_query("☀️ 河川水質"))
        self.assertEqual("कि", normalize_query("कि"))

    def test_discarded_symbols_take_their_marks_with_them(self):
        for symbol in ("☀", "☀️", "☀︎", "☀️\u0301", "…️"):
            with self.subTest(symbol=symbol):
                query = normalize_query(f"河川{symbol}水質")
                self.assertEqual("河川 水質", query)
                self.assertEqual(query, normalize_query(query))
        self.assertEqual("कि 水質", normalize_query("कि☀️水質"))
        self.assertEqual("葛\U000e0100", normalize_query("葛\U000e0100"))

    def test_an_emphasized_heading_and_an_empty_image_become_plain_text(self):
        self.assertEqual(
            {"snippet": "Overview Water"},
            results.card_snippet(
                "## **Overview** ![](https://example.test/a.png) Water"
            ),
        )

    def test_flattened_headings_and_links_keep_only_their_text(self):
        notes = (
            "Site # 14. ## Samples [Map](https://example.test/a_(b)) "
            '### Methods [Guide](https://example.test/guide "Read")'
        )
        self.assertEqual(
            {"snippet": "Site # 14. Samples Map Methods Guide"},
            results.card_snippet(notes),
        )

    def test_ordinary_markdown_links_keep_their_labels(self):
        for address in (
            "/dataset/abc",
            "../tables/river.csv",
            "tables/river.csv",
            "river.csv",
            "#section",
            "?year=2024",
            "mailto:sample@example.test",
            "ftp://example.test/log",
            "<https://example.test/a b>",
            "https://example.test/log 'Read'",
            "https://example.test/a b",
            "https://river_data.test/abc",
            "https://水質.測試/資料",
            "geo+map:pond",
            '<./map> "Read"',
        ):
            with self.subTest(address=address):
                notes = f"[欄位表]({address})"
                self.assertEqual(
                    {"snippet": "欄位表"}, results.card_snippet(notes)
                )

    def test_a_linked_image_keeps_only_its_label(self):
        notes = "[![地圖](map.png)](/dataset/abc)"
        self.assertEqual({"snippet": "地圖"}, results.card_snippet(notes))

    def test_an_empty_image_separates_words(self):
        notes = "River![](https://example.test/icon)levels"
        self.assertEqual(
            {"snippet": "River levels"}, results.card_snippet(notes)
        )

    def test_literal_notes_and_incomplete_links_stay_visible(self):
        for text in (
            "[試辦](未核定)",
            "[試辦](未核定:2025)",
            "[x](未核定)",
            "[x](revised)",
            "[x](https://example.test/a(b)",
            "[x](<https://example.test/a)",
            "[x](https://)",
            "[x](note:)",
            "[A.B](revised)",
            "[x](https://example.test/a",
            r"\[x](https://example.test/)",
        ):
            with self.subTest(text=text):
                self.assertEqual({"snippet": text}, results.card_snippet(text))
        self.assertEqual(
            {"snippet": "A map B"},
            results.card_snippet("A[map](HTTP://example.test)B"),
        )
        self.assertEqual(
            {"snippet": "A B, mail"},
            results.card_snippet("[A](./a)[B](./b), [mail](mailto:a@b)"),
        )

    def test_link_labels_preserve_their_words_and_neighbours(self):
        long = "A" * 256
        for notes, expected in (
            ("[  Map  ](./a)", "Map"),
            ("A[![ ](./icon)](./a)B", "A B"),
            ("A[![](./icon)](./a)B", "A B"),
            ("[__Map__](./a)2", "Map 2"),
            ("[**Map** and key](./a)", "Map and key"),
            (f"[**{long}**](./a)2", f"{long} 2"),
            ("河[Map](./a)川", "河Map川"),
            ("A[河](./a)B", "A河B"),
            ("A[河Map](./a)B", "A河Map B"),
            ("A[Map河](./a)B", "A Map河B"),
            ("A,[Map](./a)!", "A,Map!"),
            ("[Map](./a)+1", "Map +1"),
        ):
            with self.subTest(notes=notes):
                self.assertEqual(
                    {"snippet": expected}, results.card_snippet(notes)
                )

        # The label is read before the card strips general emphasis.
        self.assertEqual(
            results.link_labels(f"[__{long}__](./a)2"), f"{long} 2"
        )
        self.assertEqual(results.link_labels("A[ map ](./a)B"), "A map B")

    def test_emphasis_marks_go_only_around_words_that_they_touch(self):
        long = "水" * 256
        for notes, expected in (
            (f"**{long}** a", f"{long} a"),
            (f"**{long}水** a", f"**{long}水** a"),
            ("*a * b*", "a * b"),
            ("* a*", "* a*"),
        ):
            with self.subTest(notes=notes[:9]):
                self.assertEqual(
                    {"snippet": expected}, results.card_snippet(notes)
                )

    def test_a_card_does_not_repeat_its_title_as_description(self):
        source = report("water", count=1)
        row = source["results"][0]
        row.update(title="River levels", notes="**River levels**.")
        found = ValidatedSearch.from_report(
            "water", source, conditions={}, manifest_sha256="b" * 64
        )
        self.assertEqual("", found.cards()[0]["snippet"])
        self.assertEqual("**River levels**.", found.rows[0]["notes"])

    def test_a_cut_keeps_accented_words_whole(self):
        prefix = "x" * (MAX_SNIPPET_CHARS - 5)
        self.assertEqual(
            {"snippet": prefix + "…", "snippet_truncated": True},
            results.card_snippet(prefix + " prévisions"),
        )

    def test_card_snippets_match_fixture_goldens(self):
        query = "氣候"
        source = report(query)
        expected = [
            "這是第 1 個候選資料的連續證據,包含 ERA5 與 WRF。",
            "這是第 2 個候選資料的連續證據,包含 ERA5 與 WRF。",
            "這是第 3 個候選資料的連續證據,包含 ERA5 與 WRF。",
            "這是第 4 個候選資料的連續證據,包含 ERA5 與 WRF。",
            "這是第 5 個候選資料的連續證據,包含 ERA5 與 WRF。",
        ]
        notes = source["results"][0]["notes"]
        source["results"][0]["notes"] = (
            f"## 資料 **{notes}** [手冊](https://example.test/guide)"
        )
        expected[0] = f"資料 {expected[0]} 手冊"
        found = ValidatedSearch.from_report(
            query, source, conditions={}, manifest_sha256="b" * 64
        )
        self.assertEqual(
            [snippet.encode() for snippet in expected],
            [card["snippet"].encode() for card in found.cards()],
        )

    def test_card_snippet_bounds_formatting_work(self):
        query = "氣候"
        source = report(query, count=1)
        limit = STRING_LIMITS["notes"]
        for kind, fragment in (("link", "["), ("emphasis", "*note ")):
            with self.subTest(kind=kind):
                repeats = limit // len(fragment) + 1
                source["results"][0]["notes"] = (fragment * repeats)[:limit]
                found = ValidatedSearch.from_report(
                    query, source, conditions={}, manifest_sha256="b" * 64
                )
                with patch.object(
                    results,
                    "_MARKDOWN_HEADING",
                    Mock(wraps=results._MARKDOWN_HEADING),
                ) as first_pattern:
                    snippet = found.cards()[0]["snippet"]
                # Every pattern works on the text the first one receives.
                (_, formatted), _ = first_pattern.sub.call_args
                self.assertLessEqual(len(formatted), 4 * MAX_SNIPPET_CHARS)
                self.assertLessEqual(len(snippet), MAX_SNIPPET_CHARS)
                self.assertTrue(snippet.endswith("…"))

    def test_only_a_server_cut_marks_the_public_excerpt(self):
        source = report("水質", count=1)
        for notes, cut in (
            ("水" * 1997 + "...", False),
            ("水" * 1999 + "例外", True),
            (" " * 8000 + "例外", True),
        ):
            with self.subTest(cut=cut, size=len(notes)):
                source["results"][0]["notes"] = notes
                found = ValidatedSearch.from_report(
                    "水質", source, conditions={}, manifest_sha256="b" * 64
                )
                card = Card.model_validate(
                    {
                        **found.cards()[0],
                        "condition_status": "not_checked",
                    }
                )
                public = PublicCard.model_validate(
                    card.model_dump()
                ).model_dump(exclude_unset=True)
                self.assertEqual(cut, "snippet_truncated" in public)
                self.assertEqual(cut, public.get("snippet_truncated", False))
                self.assertTrue(
                    public["snippet"].endswith("…" if cut else "...")
                )

    def test_a_description_that_fits_needs_no_ellipsis(self):
        text = "水" * MAX_SNIPPET_CHARS
        self.assertEqual({"snippet": text}, results.card_snippet(text))
        self.assertEqual(
            {"snippet": text}, results.card_snippet(" " * 6000 + text)
        )

    def test_shared_fixture_import_needs_no_test_suites_or_http_dependencies(
        self,
    ):
        from tests.support import dataset_fixtures as fixtures

        self.assertIs(IDS, fixtures.IDS)
        self.assertIs(report, fixtures.report)
        self.assertIs(result, fixtures.result)
        root = repository_root()
        probe = (
            root / "tests/support/fixture_data/import_retrieval_fixtures.py"
        )
        completed = subprocess.run(
            [sys.executable, "-I", "-S", "-B", str(probe), str(root)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(
            completed.stdout.strip(), "shared fixtures import independently"
        )

    def test_cards_expose_only_server_validated_fields_and_bound_snippets(
        self,
    ):
        query = "ＥＲＡ５／WRF？"
        source = report(query)
        source["results"][0]["notes"] = "資料" * 2000
        found = ValidatedSearch.from_report(
            query, source, conditions={}, manifest_sha256="b" * 64
        )
        cards = found.cards()
        self.assertEqual(len(cards), TOP_K)
        self.assertEqual(
            found.query_sha256,
            hashlib.sha256(normalize_query(query).encode()).hexdigest(),
        )
        expected = {
            "rank",
            "dataset_id",
            "title",
            "url",
            "snippet",
            "organization_title",
            "licence",
            "file_count",
            "resource_formats",
            "metadata_modified",
            "temporal_coverage",
            "resource_context",
        }
        for rank, card in enumerate(cards, 1):
            fields = (
                expected | {"snippet_truncated"} if rank == 1 else expected
            )
            self.assertEqual(set(card), fields)
            self.assertEqual(card["rank"], rank)
        self.assertEqual(len(cards[0]["snippet"]), 2000)
        self.assertEqual(cards[0]["url"], source["results"][0]["url"])
        self.assertEqual(cards[0]["resource_context"], [])
        json.dumps(cards, ensure_ascii=False, allow_nan=False).encode()

    def test_a_licence_is_a_known_id_or_a_text_and_never_both(self):
        for licence in ({"id": "cc-by"}, {"text": "cc-by"}, None):
            with self.subTest(licence=licence):
                source = report("水質", count=1)
                source["results"][0].update(licence=licence, resource_count=0)
                (card,) = ValidatedSearch.from_report(
                    "水質", source, conditions={}, manifest_sha256="b" * 64
                ).cards()
                self.assertEqual(
                    (licence, 0), (card["licence"], card["file_count"])
                )
        for licence in (
            "cc-by",
            {},
            {"id": "station-1"},
            {"id": ["cc-by"]},
            {"text": ""},
            {"text": "條" * 513},
            {"id": "cc-by", "text": "CC BY"},
        ):
            with self.subTest(licence=licence):
                source = report("水質", count=1)
                source["results"][0]["licence"] = licence
                with self.assertRaises(ResultError):
                    ValidatedSearch.from_report(
                        "水質", source, conditions={}, manifest_sha256="b" * 64
                    )

    def test_resource_context_is_required_grounded_bounded_and_copied(self):
        source = report("水質", count=1)
        context = {
            "resource_id": IDS[1],
            "name": "水質觀測",
            "format": "CSV",
            "url": source["results"][0]["url"] + "/resource/" + IDS[1],
            "columns": ["測站", "水溫"],
            "excerpt": "",
        }
        source["results"][0]["resource_context"] = [copy.deepcopy(context)]
        found = ValidatedSearch.from_report(
            "水質", source, conditions={}, manifest_sha256="b" * 64
        )
        source["results"][0]["resource_context"][0]["columns"].clear()
        cards = found.cards()
        self.assertEqual(cards[0]["resource_context"], [context])
        cards[0]["resource_context"][0]["columns"].append("invented")
        self.assertEqual(found.cards()[0]["resource_context"], [context])
        for value in (
            None,
            "missing",
            [context] * 4,
            [{**context, "extra": "untrusted"}],
            [{**context, "columns": ["x"] * 33}],
            [{**context, "excerpt": "not CSV metadata"}],
            [
                {
                    **context,
                    "url": "https://data.depositar.io/dataset/other/resource/"
                    + IDS[1],
                }
            ],
        ):
            invalid = copy.deepcopy(source)
            if value == "missing":
                del invalid["results"][0]["resource_context"]
            else:
                invalid["results"][0]["resource_context"] = value
            with self.subTest(value=value), self.assertRaises(ResultError):
                ValidatedSearch.from_report(
                    "水質", invalid, conditions={}, manifest_sha256="b" * 64
                )

    def test_format_match_is_checked_and_detached_from_the_report(self):
        wanted = {"formats": formats(["PDF"])}
        source = report("水質", count=1, conditions=wanted)
        row = source["results"][0]
        read = {"name": "levels", "reason": "read", "format": "PDF"}
        row["format_match"] = dict(read)
        found = ValidatedSearch.from_report(
            "水質", source, conditions=wanted, manifest_sha256="b" * 64
        )
        row["format_match"].clear()
        found.cards()[0]["format_match"].clear()
        self.assertEqual(read, found.cards()[0]["format_match"])
        conflict = dict(read, reason="conflict", declared="7Z")
        row["format_match"] = conflict
        self.assertEqual(
            conflict, results.validate_result(row)["format_match"]
        )
        for bad in (
            dict(read, name="水" * 161),
            dict(read, declared="CSV"),
            dict(read, format="XLSX"),
            dict(conflict, declared="PDF"),
            dict(conflict, declared=None),
            dict(conflict, declared="zip"),
            dict(conflict, declared="A" * 13),
        ):
            with self.subTest(bad=bad), self.assertRaises(ResultError):
                results.validate_result(dict(row, format_match=bad))

    def test_malformed_retrieval_shapes_fail_closed(self):
        query = "臺灣氣候資料"

        def reject(case, malformed):
            with self.subTest(case=case), self.assertRaises(ResultError):
                ValidatedSearch.from_report(
                    query, malformed, conditions={}, manifest_sha256="b" * 64
                )

        for field, value in (
            ("manifest_sha256", "c" * 64),
            ("manifest_sha256", True),
            ("conditions", {"formats": formats(["CSV"])}),
            ("conditions", None),
            ("ranking", "fess-rrf"),
            ("query", query),
            ("query_sha256", "0" * 64),
        ):
            reject((field, value), {**report(query), field: value})
        reject("six results", report(query, count=6))

        for field, value in (
            ("model_url", "https://evil.example"),
            ("raw_score", 9.0),
            ("rank_fusion_score", math.nan),
            ("rank_fusion_score", math.inf),
            ("rank_fusion_score", -math.inf),
            ("rank_fusion_score", 0),
            ("rank_fusion_score", -1),
            ("rank_fusion_score", True),
            ("url", "https://user@data.depositar.io/dataset/dataset-1"),
            ("url", "https://data.depositar.io:443/dataset/dataset-1"),
            ("url", "https://data.depositar.io/dataset/dataset-1?q=secret"),
            ("url", "https://data.depositar.io/dataset/dataset-1#fragment"),
            ("url", "https://data.depositar.io/dataset/"),
            ("url", "https://data.depositar.io/dataset/%64ataset-1"),
        ):
            source = report(query)
            source["results"][0][field] = value
            reject((field, value), source)

        for change in (
            {"dataset_id": IDS[0]},
            {"name": "dataset-1", "url": result(1, 1.0)["url"]},
            {"rank_fusion_score": 2.0},
        ):
            source = report(query)
            source["results"][1].update(change)
            reject(("second result", change), source)

    def test_a_card_names_the_county_and_unavailable_files(self):
        card = {}
        results.add_card_facts(
            card,
            result(1, 1),
            {
                "extent": {
                    "provenance": "file_coordinates",
                    "codes": ["63000050"],
                },
                "inferred_file_access": "none",
            },
        )
        self.assertEqual(["63000"], card["coverage_counties"])
        self.assertEqual("files", card["coverage_source"])
        self.assertEqual(
            [{"condition": "file_access", "value": "none"}], card["notes"]
        )

    def test_nearby_cards_use_the_same_town_as_the_area_filter(self):
        key = "near:10019010"
        rows = {
            name: {"extent": {"provenance": "geometry", "codes": [code]}}
            for name, code in (("town", "66000010"), ("nearby", "66000020"))
        }
        self.assertEqual(set(rows), code_area_members(rows, key))
        for expected, row in rows.items():
            self.assertEqual(expected, results.place_relation(row, key))

    def test_only_a_nearby_search_labels_a_neighbour_as_nearby(self):
        code = "63000010"
        neighbor = next(iter(results.spatial.areas()[code][1]))
        row = {"extent": {"provenance": "geometry", "codes": [neighbor]}}
        for kind, expected in (("county", "outside"), ("near", "nearby")):
            self.assertEqual(
                expected, results.place_relation(row, f"{kind}:{code}")
            )

    def test_a_single_hit_must_still_have_a_positive_score(self):
        with self.assertRaises(ResultError):
            results.validate_result(result(1, 0))

    def test_an_internal_error_is_not_a_bad_card(self):
        with (
            patch.object(
                results, "validate_card_licence", side_effect=RuntimeError
            ),
            self.assertRaises(RuntimeError),
        ):
            results.validate_result(result(1, 1))

    def test_a_card_can_name_all_three_searchers_but_no_duplicates(self):
        row = result(1, 1)
        row["searchers"].append("opensearch-exact")
        results.validate_result(row)
        for change in (
            {"tags": ["river", "river"]},
            {"groups": ["x"] * 65},
            {"inferred_language": "invented"},
        ):
            with self.assertRaises(ResultError):
                results.validate_result({**row, **change})

    def test_only_a_reported_vector_failure_warns_the_reader(self):
        source = report("water")
        for value in (None, True):
            if value is not None:
                source["vector_fallback"] = value
            found = ValidatedSearch.from_report(
                "water", source, conditions={}, manifest_sha256="b" * 64
            )
            self.assertIs(found.vector_fallback, value is True)
        source["vector_fallback"] = False
        with self.assertRaises(ResultError):
            ValidatedSearch.from_report(
                "water", source, conditions={}, manifest_sha256="b" * 64
            )

    def test_canonical_percent_encoded_slug_and_resource_count_boundary(self):
        query = "臺灣資料"
        boundary = report(query)
        slug = "臺灣 資料"
        boundary["results"][0]["name"] = slug
        boundary["results"][0]["url"] = (
            "https://data.depositar.io/dataset/"
            + urllib.parse.quote(slug, safe="")
        )
        boundary["results"][0]["resource_count"] = 100_000
        found = ValidatedSearch.from_report(
            query, boundary, conditions={}, manifest_sha256="b" * 64
        )
        self.assertEqual(
            found.cards()[0]["url"], boundary["results"][0]["url"]
        )
        self.assertEqual(100_000, found.cards()[0]["file_count"])
        too_large = copy.deepcopy(boundary)
        too_large["results"][0]["resource_count"] = 100_001
        with self.assertRaises(ResultError):
            ValidatedSearch.from_report(
                query, too_large, conditions={}, manifest_sha256="b" * 64
            )
        for dot_slug in (".", ".."):
            invalid = copy.deepcopy(boundary)
            invalid["results"][0]["name"] = dot_slug
            invalid["results"][0]["url"] = (
                "https://data.depositar.io/dataset/" + dot_slug
            )
            with self.subTest(slug=dot_slug), self.assertRaises(ResultError):
                ValidatedSearch.from_report(
                    query, invalid, conditions={}, manifest_sha256="b" * 64
                )

    def test_builtin_boundary_rejects_container_and_scalar_subclasses(self):
        class LyingList(list):
            def __len__(self):
                return 5

        class EvilString(str):
            def __getitem__(self, key):
                raise RuntimeError("private scalar detail")

        query = "臺灣資料"
        six_rows = report(query)
        six_rows["results"] = LyingList(
            [result(i, 1.0 / i) for i in range(1, 7)]
        )
        with self.assertRaises(ResultError):
            ValidatedSearch.from_report(
                query, six_rows, conditions={}, manifest_sha256="b" * 64
            )
        evil_scalar = report(query)
        evil_scalar["results"][0]["notes"] = EvilString(
            "private scalar detail"
        )
        with self.assertRaises(ResultError) as caught:
            ValidatedSearch.from_report(
                query, evil_scalar, conditions={}, manifest_sha256="b" * 64
            )
        self.assertNotIn("private scalar detail", str(caught.exception))

    def test_retrieval_text_must_be_safe_utf8_nfkc_without_controls(self):
        query = "臺灣資料"
        for text in ("臺灣氣候資料", "Café", "資料 🌦"):
            source = report(query, count=1)
            source["results"][0]["title"] = text
            with self.subTest(text=text):
                self.assertEqual(
                    ValidatedSearch.from_report(
                        query, source, conditions={}, manifest_sha256="b" * 64
                    ).cards()[0]["title"],
                    text,
                )
        prohibited = (
            "bad\ud800",
            "fullwidth，comma",
            "left\x00right",
            "zero\u200bwidth",
        )
        bidi = (
            0x061C,
            0x200E,
            0x200F,
            0x202A,
            0x202B,
            0x202C,
            0x202D,
            0x202E,
            0x2066,
            0x2067,
            0x2068,
            0x2069,
        )
        for text in (*prohibited, *(f"left{chr(code)}right" for code in bidi)):
            malformed = report(query)
            malformed["results"][0]["title"] = text
            with self.subTest(text=repr(text)), self.assertRaises(ResultError):
                ValidatedSearch.from_report(
                    query, malformed, conditions={}, manifest_sha256="b" * 64
                )

    def test_empty_results_and_actual_maximum_remain_supported(self):
        query = "資料"
        self.assertEqual(
            ValidatedSearch.from_report(
                query,
                report(query, count=0),
                conditions={},
                manifest_sha256="b" * 64,
            ).cards(),
            [],
        )
        tied = report(query, count=2)
        for row in tied["results"]:
            row["rank_fusion_score"] = 0.5
        found = ValidatedSearch.from_report(
            query, tied, conditions={}, manifest_sha256="b" * 64
        )
        self.assertEqual(
            [card["dataset_id"] for card in found.cards()], IDS[:2]
        )
        # The worker can return twice the page size for ranking.
        for maximum in (20, 40):
            with self.subTest(maximum=maximum):
                full = ValidatedSearch.from_report(
                    query,
                    report(query, count=maximum),
                    maximum=maximum,
                    conditions={},
                    manifest_sha256="b" * 64,
                )
                self.assertEqual(len(full.cards()), maximum)
        for maximum in (False, 0, MAX_RETRIEVED + 1):
            with self.subTest(maximum=maximum), self.assertRaises(ResultError):
                ValidatedSearch.from_report(
                    query,
                    report(query),
                    maximum=maximum,
                    conditions={},
                    manifest_sha256="b" * 64,
                )

    def test_validated_nested_collections_do_not_alias_the_report_or_cards(
        self,
    ):
        query = "氣候資料"
        source = report(query)
        found = ValidatedSearch.from_report(
            query, source, conditions={}, manifest_sha256="b" * 64
        )
        source["results"][0]["resource_formats"].clear()
        source["results"][0]["temporal_coverage"]["start"] = "1900"
        self.assertEqual(found.cards()[0]["resource_formats"], ["CSV", "PDF"])
        self.assertEqual(
            found.cards()[0]["temporal_coverage"]["start"], "2020"
        )
        cards = found.cards()
        cards[0]["resource_formats"].clear()
        cards[0]["temporal_coverage"]["end"] = "2099"
        self.assertEqual(found.cards()[0]["resource_formats"], ["CSV", "PDF"])
        self.assertEqual(found.cards()[0]["temporal_coverage"]["end"], "2025")

    def test_card_keeps_the_full_language_list_and_distinct_file_years(self):
        source = report("氣候", count=1)
        row = source["results"][0]
        row["language"] = [f"lang-{n}" for n in range(32)]
        row["presentation"] = {"filename_years": [1950, 2099]}
        found = ValidatedSearch.from_report(
            "氣候", source, conditions={}, manifest_sha256="b" * 64
        )
        card = found.cards()[0]
        self.assertEqual(card["language"], row["language"])
        self.assertEqual(card["presentation"], row["presentation"])
        with self.assertRaises(ResultError):
            results.validate_result({**row, "language": "English"})
        for years in ([1949], [2100], [1950, 1950]):
            with self.subTest(years=years), self.assertRaises(ResultError):
                row["presentation"] = {"filename_years": years}
                ValidatedSearch.from_report(
                    "氣候", source, conditions={}, manifest_sha256="b" * 64
                )

    def test_temporal_coverage_preserves_precision_and_exposes_all_statuses(
        self,
    ):
        for start, end, status in (
            ("2024", "2025", "complete"),
            ("2024-2", "2024-02-29", "complete"),
            ("2024", None, "partial"),
            (None, "2024-12", "partial"),
            (None, None, "absent"),
            ("not a date", "2024", "invalid"),
            ("2025", "2024", "invalid"),
            ("2024-02-30", None, "invalid"),
        ):
            for shown in ({}, {"source": "metadata"}):
                with self.subTest(start=start, end=end, shown=shown):
                    source = report("氣候", count=1)
                    coverage = {
                        "start": start,
                        "end": end,
                        "status": status,
                        **shown,
                    }
                    source["results"][0]["temporal_coverage"] = coverage
                    card = ValidatedSearch.from_report(
                        "氣候", source, conditions={}, manifest_sha256="b" * 64
                    ).cards()[0]
                    self.assertEqual(card["temporal_coverage"], coverage)
                    self.assertEqual(
                        card["metadata_modified"], "2026-09-10T00:00:00"
                    )
        source = report("氣候", count=1)
        coverage = {
            "start": "2025-05",
            "end": "2025-05",
            "status": "complete",
            "source": "title",
        }
        source["results"][0]["temporal_coverage"] = coverage
        card = ValidatedSearch.from_report(
            "氣候", source, conditions={}, manifest_sha256="b" * 64
        ).cards()[0]
        self.assertEqual(card["temporal_coverage"], coverage)

    def test_malformed_or_inconsistent_temporal_coverage_fails_closed(self):
        class StringSubclass(str):
            pass

        class DictSubclass(dict):
            pass

        complete = {"start": "2024", "end": "2024", "status": "complete"}
        for coverage in (
            None,
            [],
            {},
            DictSubclass(complete),
            {**complete, "created": "2020"},
            {**complete, "start": True},
            {**complete, "start": ""},
            {**complete, "start": "x" * 129, "status": "invalid"},
            {**complete, "start": "2024\u202e", "status": "invalid"},
            {**complete, "start": "bad\ud800", "status": "invalid"},
            {**complete, "start": StringSubclass("2024")},
            {**complete, "start": "２０２４", "status": "invalid"},
            {**complete, "start": "2024\n", "status": "invalid"},
            {**complete, "status": StringSubclass("complete")},
            {**complete, "status": True},
            {**complete, "status": "match"},
            {**complete, "status": "absent"},
            {**complete, "start": None},
            {**complete, "start": "invalid date"},
            {**complete, "start": "2025"},
            {"start": None, "end": None, "status": "invalid"},
            # A title's period is always complete; no other source exists.
            {**complete, "source": "file"},
            {**complete, "source": None},
            {**complete, "source": StringSubclass("title")},
            {
                "start": "2024",
                "end": None,
                "status": "partial",
                "source": "title",
            },
            {
                "start": None,
                "end": None,
                "status": "absent",
                "source": "title",
            },
        ):
            with self.subTest(coverage=repr(coverage)):
                source = report("氣候", count=1)
                source["results"][0]["temporal_coverage"] = coverage
                with self.assertRaises(ResultError):
                    ValidatedSearch.from_report(
                        "氣候", source, conditions={}, manifest_sha256="b" * 64
                    )
        source = report("氣候", count=1)
        del source["results"][0]["temporal_coverage"]
        with self.assertRaises(ResultError):
            ValidatedSearch.from_report(
                "氣候", source, conditions={}, manifest_sha256="b" * 64
            )

    def test_empty_conditions_bind_the_same_report_contract(
        self,
    ):
        for conditions in (
            {},
            {"time": {"start": "2025-01-01", "end": None}},
            {"formats": formats(["CSV", "PDF"], exclude=["ZIP"])},
        ):
            with self.subTest(conditions=conditions):
                source = report("水質", conditions=conditions)
                found = ValidatedSearch.from_report(
                    "水質",
                    source,
                    conditions=conditions,
                    manifest_sha256="b" * 64,
                )
                self.assertEqual(len(found.cards()), TOP_K)
                different = {"formats": formats(["ZIP"])}
                with self.assertRaises(ResultError):
                    ValidatedSearch.from_report(
                        "水質",
                        source,
                        conditions=different,
                        manifest_sha256="b" * 64,
                    )


if __name__ == "__main__":
    unittest.main()
