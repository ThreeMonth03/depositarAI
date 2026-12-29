"""Which datasets lead the summary and how the decisions are counted."""

import unittest

from depositarai.api.conversation.overview import ask as overview
from depositarai.api.shared.stages import (
    MAX_OVERVIEW_CANDIDATES,
    capture_stages,
)
from tests.support.dataset_fixtures import (
    IDS,
)
from tests.support.overview_fixtures import (
    dataset,
    draft,
    shown,
)


def test_a_confirmed_partial_match_can_lead_the_summary():
    first = draft(1, "收錄雨量")
    assert not shown(first, confirmed_sources=[2])
    second = draft(2, "收錄水溫", "partly")
    items = shown(first, second, confirmed_sources=[2])
    assert [item["sources"] for item in items] == [[1], [2]]


class SelectionTests(unittest.TestCase):
    def test_the_closest_dataset_is_named_when_none_matches(self):
        drafts = [draft(2, "收錄魚類相片", "no"), draft(1, "收錄水溫", "no")]
        self.assertEqual(
            [
                {
                    "text": "最接近的是〈綠島溪流水質〉，"
                    "但看起來不完全符合你的需求。這筆資料收錄水溫。",
                    "sources": [1],
                }
            ],
            shown(*drafts),
        )
        [item] = shown(draft(2, "has fish photographs", "no"), english=True)
        self.assertEqual(
            "The closest match is “珊瑚礁魚類”, but it doesn’t seem to fit "
            "your request exactly. It has fish photographs.",
            item["text"],
        )
        # A rejected text does not make another dataset the closest.
        drafts = [draft(1, "見 #2", "no"), draft(2, "收錄魚類相片", "no")]
        datasets = [dataset(formats=["CSV"]), dataset("珊瑚礁魚類")]
        for english, expected in (
            (
                False,
                "最接近的是〈綠島溪流水質〉（CSV），"
                "但看起來不完全符合你的需求。",
            ),
            (
                True,
                "The closest match is “綠島溪流水質” (CSV), but it doesn’t "
                "seem to fit your request exactly.",
            ),
        ):
            self.assertEqual(
                [{"text": expected, "sources": [1]}],
                shown(*drafts, datasets=datasets, english=english),
            )

    def test_only_a_written_no_says_that_the_closest_does_not_fit(self):
        for match in (None, "No", "perhaps", ["no"]):
            for english, words, expected in (
                (False, "收錄水溫", "最接近的是〈綠島溪流水質〉，收錄水溫。"),
                (
                    True,
                    "covers streams",
                    "The closest match is “綠島溪流水質”, which covers "
                    "streams.",
                ),
            ):
                with self.subTest(match=match, english=english):
                    drafts = [
                        draft(1, words, match),
                        draft(2, words, "no"),
                    ]
                    [item] = shown(*drafts, english=english)
                    self.assertEqual(expected, item["text"])
        # A dataset that matches is described without the others.
        [item] = shown(draft(1, "收錄水溫", "no"), draft(2, "收錄魚類相片"))
        self.assertEqual("〈珊瑚礁魚類〉收錄魚類相片。", item["text"])

    def test_one_lead_says_that_a_match_may_be_partial(self):
        for matches, sources, chinese, english in (
            ("yes yes", [1, 2], "", ""),
            (
                "partly no",
                [1],
                "這筆資料可能只符合部分需求：",
                "This may only partly match your request: ",
            ),
            (
                "partly partly",
                [1, 2],
                "以下資料可能只符合部分需求：",
                "These may only partly match your request: ",
            ),
            ("yes partly partly", [1, 2, 3], "另外可參考：", "Also related: "),
            ("partly yes partly", [2, 1, 3], "另外可參考：", "Also related: "),
        ):
            with self.subTest(matches=matches):
                # The lead stands before the first partial match only.
                leads = [""] * len(sources)
                leads[matches.count("yes") if chinese else 0] = chinese
                self.assertEqual(
                    (sources, leads),
                    self.leads(matches, "收錄水溫", "〈", english=False),
                )
                leads = [lead and english for lead in leads]
                self.assertEqual(
                    (sources, leads),
                    self.leads(matches, "covers streams", "“", english=True),
                )

    def leads(self, matches, explanation, quote, *, english):
        """The sources in shown order, and the text before each title."""
        drafts = [
            draft(source, explanation, match)
            for source, match in enumerate(matches.split(), 1)
        ]
        items = shown(*drafts, english=english)
        sources = [source for item in items for source in item["sources"]]
        return sources, [item["text"].partition(quote)[0] for item in items]

    def test_the_verdict_and_then_the_search_order_decide(self):
        for verdicts, sources in (
            ({1: "partly", 2: "no", 3: "yes"}, [[3], [1]]),
            ({3: "yes", 1: "yes", 2: "yes"}, [[1], [2], [3]]),
            ({3: "partly", 2: "partly", 1: "no"}, [[2], [3]]),
            ({3: "no", 2: "no"}, [[2]]),
        ):
            with self.subTest(verdicts=verdicts):
                drafts = [
                    draft(source, "收錄水溫紀錄", match)
                    for source, match in verdicts.items()
                ]
                self.assertEqual(
                    sources, [item["sources"] for item in shown(*drafts)]
                )

    def test_datasets_that_meet_the_conditions_are_chosen_first(self):
        drafts = [
            draft(1, "收錄溪流的水溫"),
            draft(2, "收錄溪流的水溫"),
            draft(3, "收錄溪流的水溫"),
            draft(4, "收錄魚類相片", "partly"),
        ]
        # Among the chosen ones, a full match is shown before a partial one.
        for confirmed, sources in (
            ([4], [1, 2, 4]),
            ([3], [3, 1, 2]),
            ([3, 4], [3, 1, 4]),
            (None, [1, 2, 3]),
        ):
            with self.subTest(confirmed=confirmed):
                self.assertEqual(
                    [[source] for source in sources],
                    [
                        item["sources"]
                        for item in shown(
                            *drafts,
                            datasets=[dataset()] * 4,
                            confirmed_sources=confirmed,
                        )
                    ],
                )
        # Another subject is only the closest, also when it alone meets them.
        for match in ("yes", "no"):
            with self.subTest(match=match):
                [item] = shown(
                    draft(1, "收錄魚類相片", match),
                    draft(2, "收錄魚類相片", "no"),
                    confirmed_sources=[2],
                )
                self.assertEqual(
                    "最接近的是〈珊瑚礁魚類〉，但看起來不完全符合你的需求。"
                    "這筆資料收錄魚類相片。",
                    item["text"],
                )

    def test_a_dataset_that_meets_the_conditions_is_named_in_any_case(self):
        broken = draft(1, "收錄 87 個測站的水溫")
        fine = draft(2, "收錄魚類相片")
        datasets = [
            dataset(
                coverage={"start": "2023", "end": "2025"}, formats=["CSV"]
            ),
            dataset("珊瑚礁魚類"),
        ]
        for english, expected in (
            (
                False,
                "〈綠島溪流水質〉（2023–2025 年，CSV）。",
            ),
            (
                True,
                "“綠島溪流水質” (2023–2025, CSV).",
            ),
        ):
            other = fine if not english else draft(2, "has fish photographs")
            with (
                self.subTest(english=english),
                capture_stages(True) as trace,
            ):
                first, second = shown(
                    other,
                    broken,
                    datasets=datasets,
                    request="CSV",
                    english=english,
                    confirmed_sources=[1],
                )
                self.assertEqual({"text": expected, "sources": [1]}, first)
                self.assertEqual([2], second["sources"])
                self.assertEqual(
                    ["metadata_fallback", "kept", "invalid_text"],
                    [row["decision"] for row in trace.overview],
                )
        # It is named even if the model calls it another subject.
        for confirmed, expected in (
            (None, "〈珊瑚礁魚類〉收錄魚類相片。"),
            (
                [1],
                "最接近的是〈綠島溪流水質〉，但看起來不完全符合你的需求。",
            ),
        ):
            with self.subTest(confirmed=confirmed):
                [item] = shown(
                    fine,
                    draft(1, "收錄 87 個測站的水溫", "no"),
                    confirmed_sources=confirmed,
                )
                self.assertEqual(expected, item["text"])

    def test_a_draft_must_describe_one_listed_dataset_once(self):
        for value in (
            draft(0, "收錄水溫"),
            draft(4, "收錄水溫"),
            draft(True, "收錄水溫"),
            {"contains": "收錄水溫", "match": "yes"},
            "收錄水溫",
        ):
            with (
                self.subTest(value=value),
                capture_stages(True) as trace,
            ):
                self.assertEqual([], shown(value))
                self.assertEqual(
                    "invalid_sources", trace.overview[0]["decision"]
                )
        repeated = shown(draft(1, "收錄水溫"), draft(1, "收錄酸鹼值"))
        self.assertEqual(
            [{"text": "〈綠島溪流水質〉收錄水溫。", "sources": [1]}], repeated
        )

    def test_an_incomplete_draft_does_not_remove_a_good_one(self):
        good = draft(1, "收錄水溫")
        for value, sources in (
            ({"source": 2, "match": "yes"}, [[2], [1]]),
            (draft(2, None), [[2], [1]]),
            # Without a verdict, it is only the closest that meets them.
            ({"source": 2, "contains": "收錄魚類"}, [[2]]),
            (draft(2, "收錄魚類", "perhaps"), [[2]]),
        ):
            with self.subTest(value=value):
                items = shown(good, value, confirmed_sources=[2])
                self.assertEqual(sources, [item["sources"] for item in items])
                self.assertEqual(
                    [good["source"]], shown(good, value)[0]["sources"]
                )

    def test_at_most_three_sentences_are_shown_and_the_trace_is_bounded(self):
        datasets = [dataset(f"測站{name}") for name in "甲乙丙丁戊"]
        drafts = [draft(number, "收錄水溫") for number in range(1, 6)]
        drafts += [draft(9, "收錄水溫")] * MAX_OVERVIEW_CANDIDATES
        with capture_stages(True) as trace:
            result = shown(*drafts, datasets=datasets)
        self.assertEqual([[1], [2], [3]], [x["sources"] for x in result])
        stage = trace.overview_data(IDS[:5], "ok")
        self.assertEqual(len(drafts), stage["input_count"])
        self.assertEqual(MAX_OVERVIEW_CANDIDATES, len(stage["candidates"]))
        self.assertEqual(
            ["kept"] * 3 + ["sentence_limit"] * 2 + ["invalid_sources"],
            [row["decision"] for row in stage["candidates"][:6]],
        )

    def test_empty_confirmation_rejects_an_otherwise_kept_draft(self):
        for confirmed in ([], None):
            with self.subTest(confirmed=confirmed):
                items, counts = overview.checked_sentences(
                    [draft(1, "收錄溪流的水溫")],
                    [dataset()],
                    "找水質資料",
                    english=False,
                    confirmed_sources=confirmed,
                )
                if confirmed is None:
                    self.assertEqual([1], items[0]["sources"])
                    self.assertEqual(1, len(items))
                    self.assertEqual({"kept": 1}, counts)
                else:
                    self.assertEqual([], items)
                    self.assertEqual({"no_confirmed_source": 1}, counts)

    def test_the_counts_have_no_text(self):
        _, counts = overview.checked_sentences(
            [
                draft(1, "收錄水溫"),
                draft(2, "收錄 PRIVATE 1"),
                draft(3, "收錄潮位", "no"),
            ],
            [dataset(), dataset("珊瑚礁魚類"), dataset("潮位觀測")],
            "PRIVATE",
            english=False,
        )
        self.assertEqual(
            {
                "kept": 1,
                "metadata_fallback": 1,
                "invalid_text": 1,
                "no_match": 1,
            },
            counts,
        )
