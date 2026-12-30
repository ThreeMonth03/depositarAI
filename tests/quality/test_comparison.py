"""Compare invented pond surveys, using the same plan for both captures."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from hashlib import sha256
from math import log2
from pathlib import Path

from depositarai.api.retrieval.relevance import relevance_cutoff
from depositarai.operations.evaluation import quality
from depositarai.quality.comparison import compare
from tests.quality.fixtures import capture, non_search, plan_for, turn
from tests.support.dataset_fixtures import condition_document


def survey(ids, judgments, number=1, *, scores=None):
    row = turn(None, version=number, retain_topic=number > 1)
    search = row["response"]["result"]["search"]
    card = search["cards"][0]
    search.update(
        cards=[
            dict(card, rank=rank, dataset_id=key)
            for rank, key in enumerate(ids, 1)
        ],
        candidate_count=len(ids),
    )
    search["condition_counts"]["not_checked"] = len(ids)
    if scores is not None:
        cutoff = relevance_cutoff(max(scores))
        search.update(
            rerank_scores=scores,
            rerank_relevance_cutoff=cutoff,
            relevant_count=sum(score >= cutoff for score in scores),
        )
    source = row["source_metadata"][card["dataset_id"]]
    row["source_metadata"] = dict.fromkeys(ids, source)
    if judgments is not None:
        row["relevance_review"] = {
            "catalog_manifest_sha256": search["catalog_manifest_sha256"],
            "judgments": judgments,
        }
    return row


def paired(before, after, judgments):
    baseline = capture(survey(before, judgments))
    candidate = capture(survey(after, None))
    return compare(baseline, candidate, plan_for(baseline))


class ComparisonTests(unittest.TestCase):
    def test_a_count_without_a_list_has_no_ranking_to_compare(self):
        first = survey(["reed"], {"reed": "relevant"})
        state = first["response"]["result"]["state"]
        count = non_search("ok", "catalog_count", version=2, state=state)
        count["query"] = "How many?"
        count["response"]["result"]["message"] = "No dataset matches: rain."
        run = capture(first, count)
        result = compare(run, run, plan_for(run))
        self.assertEqual("tie", result["verdict"])
        self.assertEqual([1], [r["turn"] for r in result["cases"][0]["turns"]])

        listed = survey(["reed"], {"reed": "relevant"}, 2)
        listed |= {"query": "How many?", "expected": count["expected"]}
        result = listed["response"]["result"]
        result |= {
            "reason": "catalog_count",
            "followup_notice": "The catalog has 1 datasets.",
        }
        result["search"].update(
            ranking="catalog-selection", rerank_status="not_run"
        )
        with self.assertRaisesRegex(ValueError, "only one capture"):
            compare(run, capture(first, listed), plan_for(run))

    def test_comparison_reports_different_capture_dates(self):
        before = capture(survey(["reed"], {"reed": "relevant"}))
        after = capture(survey(["reed"], None))
        before["capture_dates"] = ["2026-12-01"]
        after["capture_dates"] = ["2026-12-02"]
        result = compare(before, after, plan_for(before))
        self.assertTrue(result["different_dates"])
        self.assertEqual(
            result["capture_dates"], [["2026-12-01"], ["2026-12-02"]]
        )
        after["capture_dates"] = ["2026-02-30"]
        with self.assertRaises(ValueError):
            compare(before, after, plan_for(before))

    def test_first_card_all_gains_or_all_losses(self):
        pool = {"reed": "relevant", "moss": "irrelevant"}
        before = capture(*(survey(["moss"], pool, n) for n in range(1, 7)))
        after = capture(*(survey(["reed"], None, n) for n in range(1, 7)))
        plan = plan_for(before)
        ids = [{"case": "climate", "turn": n} for n in range(1, 7)]
        for old, new, direction in (
            (before, after, "gains"),
            (after, before, "losses"),
        ):
            first = compare(old, new, plan)["first_card"]
            self.assertEqual(ids, first[direction])
            self.assertEqual(6, first["compared"])
            self.assertEqual(0, first["unchanged"])
            self.assertEqual(1, first["p_value"])
            self.assertEqual(1, first["votes"])

    def test_first_card_equal_totals_hide_swaps(self):
        pool = {"reed": "relevant", "moss": "irrelevant"}
        before = capture(survey(["reed", "reed"], pool))
        after = capture(survey(["moss"], None))
        for run, ids in (
            (before, ["moss", "reed", "moss"]),
            (after, ["reed", "reed", "moss"]),
        ):
            for name, key in zip(["gain", "hit", "miss"], ids, strict=True):
                run["cases"].append(
                    {"id": name, "turns": [survey([key], pool)]}
                )
        after["cases"].reverse()
        first = compare(before, after, plan_for(before))["first_card"]
        self.assertEqual(4, first["compared"])
        self.assertEqual(2, first["baseline"])
        self.assertEqual(2, first["candidate"])
        self.assertEqual(2, first["unchanged"])
        self.assertEqual([{"case": "gain", "turn": 1}], first["gains"])
        self.assertEqual([{"case": "climate", "turn": 1}], first["losses"])
        self.assertEqual(1, first["p_value"])

    def test_first_card_counts_both_tails_of_an_uneven_split(self):
        pool = {"reed": "relevant", "moss": "irrelevant"}
        old = ["moss", "moss", "moss", "moss", "reed"]
        new = ["reed", "reed", "reed", "reed", "moss"]
        before = capture(survey([old[0]], pool))
        after = capture(survey([new[0]], None))
        for n, (left, right) in enumerate(zip(old[1:], new[1:], strict=True)):
            before["cases"].append(
                {"id": str(n), "turns": [survey([left], pool)]}
            )
            after["cases"].append(
                {"id": str(n), "turns": [survey([right], None)]}
            )
        first = compare(before, after, plan_for(before))["first_card"]
        self.assertEqual(5, first["votes"])
        self.assertEqual(2 * (1 + 5) / 32, first["p_value"])

    def test_six_separate_gains_and_a_tied_conversation(self):
        pool = {"reed": "relevant", "moss": "irrelevant"}
        before = capture(survey(["moss"], pool), survey(["reed"], pool, 2))
        after = capture(survey(["reed"], None), survey(["moss"], None, 2))
        for n in range(6):
            before["cases"].append(
                {"id": str(n), "turns": [survey(["moss"], pool)]}
            )
            after["cases"].append(
                {"id": str(n), "turns": [survey(["reed"], None)]}
            )
        first = compare(before, after, plan_for(before))["first_card"]
        self.assertEqual(7, len(first["gains"]))
        self.assertEqual(1, len(first["losses"]))
        self.assertEqual(0.03125, first["p_value"])
        self.assertEqual(6, first["votes"])

    def test_duplicate_question_cannot_vote_twice(self):
        run = capture(survey(["reed"], {"reed": "relevant"}))
        plan = plan_for(run)
        run["cases"].append(run["cases"][0])
        with self.assertRaises(ValueError):
            compare(run, run, plan)

    def test_missing_follow_up_names_the_turn(self):
        before = capture(survey(["reed"], None), survey(["reed"], None, 2))
        after = capture(survey(["reed"], None))
        with self.assertRaisesRegex(ValueError, "climate.*2"):
            compare(before, after, plan_for(before))

    def test_first_card_excludes_missing_and_unjudged_answers(self):
        pool = {"reed": "relevant", "moss": "undetermined"}
        before = capture(
            survey([], pool),
            survey(["reed"], pool, 2),
            survey(["moss"], pool, 3),
            survey(["reed", "moss"], pool, 4),
        )
        after = capture(
            survey(["reed"], None),
            survey([], None, 2),
            survey(["reed"], None, 3),
            survey(["reed"], None, 4),
        )
        first = compare(before, after, plan_for(before))["first_card"]
        self.assertEqual(
            [{"case": "climate", "turn": 1}], first["missing_baseline"]
        )
        self.assertEqual(
            [{"case": "climate", "turn": 2}], first["missing_candidate"]
        )
        self.assertEqual([{"case": "climate", "turn": 3}], first["unknown"])
        self.assertEqual(1, first["compared"])
        self.assertEqual(1, first["unchanged"])
        self.assertEqual(0, first["votes"])
        self.assertEqual(1, first["p_value"])

    def test_first_card_skips_questions_without_a_right_dataset(self):
        first = paired(["moss"], ["moss"], {"moss": "irrelevant"})[
            "first_card"
        ]
        self.assertEqual(0, first["compared"])
        self.assertEqual(0, first["unchanged"])

    def test_cli_names_different_questions_without_printing_queries(self):
        before = capture(survey(["reed"], {"reed": "relevant"}))
        after = capture(survey(["moss"], {"moss": "irrelevant"}))
        after["cases"][0]["id"] = "pond"
        with tempfile.TemporaryDirectory() as directory:
            args = []
            for option, value in (
                ("--plan", plan_for(before)),
                ("--input", before),
                ("--compare", after),
            ):
                path = Path(directory) / option
                path.write_text(json.dumps(value))
                args.extend([option, str(path)])
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(2, quality.main(args))
        report = json.loads(output.getvalue())
        self.assertEqual("invalid_input", report["status"])
        self.assertEqual(
            [{"case": "pond", "turn": 1}], report["missing_baseline"]
        )
        self.assertEqual(
            [{"case": "climate", "turn": 1}], report["missing_candidate"]
        )
        self.assertNotIn("找氣候資料", output.getvalue())
        self.assertNotIn("first_card", report)

    def test_first_loss_of_each_answer_on_both_sides(self):
        keys = ["miss", "fusion", "weak", "page", "shown"]
        before = survey(
            ["shown", "weak"], dict.fromkeys(keys, "relevant"), scores=[2, -15]
        )
        after = survey(["shown"], None, scores=[2])

        def hits(ids):
            return [{"dataset_id": key, "score": 2.0} for key in ids]

        stages = {
            "status": dict.fromkeys(
                ("bm25", "vector", "rrf", "rerank"), "executed"
            ),
            "bm25": [{"form": 0, "candidates": hits(keys[2:])}],
            "vector": [{"form": 1, "candidates": hits(["fusion"])}],
            "rrf": hits(keys[2:]),
            "rerank": hits(["shown", "page"])
            + [{"dataset_id": "weak", "score": -15.0}],
        }
        # At the cutoff, a card can still be lost at the page limit.
        stages["rerank"][1]["score"] = -6.0
        before["response"]["stages"] = stages
        old = capture(before)
        report = compare(old, capture(after), plan_for(old))
        row = report["cases"][0]["turns"][0]
        self.assertEqual(
            {
                "miss": "not_found",
                "fusion": "fusion",
                "weak": "reranking",
                "page": "page",
                "shown": "shown",
            },
            row["baseline_first_loss"],
        )
        self.assertEqual("unknown", row["candidate_first_loss"]["miss"])
        self.assertEqual("shown", row["candidate_first_loss"]["shown"])

    def test_refusal_changes_even_when_both_rankings_score_zero(self):
        ids = ["moss", "reed"]
        pool = dict.fromkeys(ids, "irrelevant")
        before = capture(
            survey(ids, pool, scores=[0, -7]),
            survey(ids, pool, 2, scores=[-11, -12]),
            survey(ids, pool, 3, scores=[0, -7]),
        )
        after = capture(
            survey(ids, None, scores=[-11, -12]),
            survey(ids, None, 2, scores=[0, -7]),
            survey(ids, None, 3, scores=[-11, -12]),
        )
        report = compare(before, after, plan_for(before))
        self.assertEqual(0, report["difference"])
        strong = report["strong_matches"]
        self.assertEqual(3, strong["no_relevant"])
        self.assertEqual(2, strong["baseline"]["false_positive"])
        self.assertEqual(1, strong["candidate"]["false_positive"])
        self.assertEqual(
            [
                ("climate", 1, "false_positive", "correct"),
                ("climate", 2, "correct", "false_positive"),
                ("climate", 3, "false_positive", "correct"),
            ],
            [
                (r["case"], r["turn"], r["baseline"], r["candidate"])
                for r in strong["changed"]
            ],
        )

    def test_missed_hit_counts_once_even_if_it_was_never_returned(self):
        pool = {"moss": "irrelevant", "reed": "relevant"}
        before = capture(survey(["moss"], pool, scores=[0]))
        after = capture(survey(["reed", "reed"], None, scores=[0, 0]))
        strong = compare(before, after, plan_for(before))["strong_matches"]
        self.assertEqual(1, strong["has_relevant"])
        self.assertEqual(1, strong["baseline"]["false_negative"])
        self.assertEqual(0, strong["candidate"]["false_negative"])
        self.assertEqual(0, strong["baseline"]["false_positive"])
        self.assertEqual("false_negative", strong["changed"][0]["baseline"])

    def test_unjudged_folded_cards_exclude_both_versions(self):
        ids = [f"pond-{i}" for i in range(11)]
        for verdict in (None, "undetermined", "invalid_reply", "timeout"):
            pool = dict.fromkeys(ids[:10], "irrelevant")
            if verdict:
                pool[ids[-1]] = verdict
            before = capture(survey(ids[:10], pool, scores=[0] * 10))
            after = capture(survey(ids, None, scores=[-11] * 11))
            report = compare(before, after, plan_for(before))
            strong = report["strong_matches"]
            self.assertEqual(1, strong["unknown"])
            self.assertEqual(0, strong["no_relevant"])
            self.assertEqual(0, strong["baseline"]["false_positive"])
            self.assertEqual([], strong["changed"])
            row = report["cases"][0]["turns"][0]
            self.assertEqual("unknown", row["baseline_strong"])
            self.assertEqual("unknown", row["candidate_strong"])

    def test_a_retry_can_resolve_a_failed_or_uncertain_judgment(self):
        for label in ("timeout", "invalid_reply", "undetermined"):
            for first, second in ((label, "relevant"), ("relevant", label)):
                with self.subTest(first=first, second=second):
                    before = capture(survey(["reed", "fern"], {"reed": first}))
                    after = capture(
                        survey(
                            ["fern", "reed"],
                            {"reed": second, "fern": "irrelevant"},
                        )
                    )
                    report = compare(before, after, plan_for(before))
                    row = report["cases"][0]["turns"][0]
                    self.assertEqual(1, row[label + "_count"])
                    self.assertIsNone(report["next_judgment"])
                    self.assertEqual(1, row["baseline_ndcg"])
                    self.assertLess(row["candidate_ndcg"], 1)

    def test_two_unresolved_judgments_still_allow_a_follow_up(self):
        before = capture(survey(["reed", "fern"], {"reed": "timeout"}))
        after = capture(
            survey(
                ["fern", "reed"],
                {"reed": "invalid_reply", "fern": "irrelevant"},
            )
        )
        report = compare(before, after, plan_for(before))
        row = report["cases"][0]["turns"][0]
        self.assertEqual(1, row["timeout_count"])
        self.assertEqual(1, row["invalid_reply_count"])
        self.assertEqual(1, report["next_judgment"]["rank"])

    def test_two_definite_judgments_must_agree(self):
        before = capture(survey(["reed"], {"reed": "relevant"}))
        after = capture(survey(["reed"], {"reed": "irrelevant"}))
        with self.assertRaisesRegex(ValueError, "conflicting judgments"):
            compare(before, after, plan_for(before))

    def test_comparison_counts_unresolved_reviews_without_scoring_misses(self):
        pool = {
            "reed": "invalid_reply",
            "fern": "timeout",
            "pond": "undetermined",
        }
        report = paired(["reed", "fern"], ["pond", "fern"], pool)
        self.assertEqual("inconclusive", report["verdict"])
        self.assertEqual(1, report["strong_matches"]["unknown"])
        self.assertEqual(0, report["first_card"]["compared"])
        row = report["cases"][0]["turns"][0]
        for name in pool.values():
            self.assertEqual(1, row[name + "_count"])

    def test_empty_lists_need_a_review_to_establish_no_answer(self):
        empty = capture(survey([], None))
        plan = plan_for(empty)
        report = compare(empty, empty, plan)["strong_matches"]
        self.assertEqual(1, report["unknown"])
        self.assertEqual(0, report["no_relevant"])
        reviewed = capture(survey([], {}))
        report = compare(empty, reviewed, plan)["strong_matches"]
        self.assertEqual(1, report["no_relevant"])
        self.assertEqual(0, report["candidate"]["false_positive"])
        self.assertEqual([], report["changed"])

    def test_unscored_search_uses_the_primary_section(self):
        report = paired(["moss"], [], {"moss": "irrelevant"})
        strong = report["strong_matches"]
        self.assertEqual(1, strong["baseline"]["false_positive"])
        self.assertEqual(0, strong["candidate"]["false_positive"])

    def test_a_folded_copy_is_not_a_second_strong_card(self):
        ids = ["moss", "reed"]
        pool = {"moss": "irrelevant", "reed": "relevant"}
        before = capture(survey(ids, pool, scores=[0, 0]))
        row = survey(ids, None, scores=[0, 0])
        for card in row["response"]["result"]["search"]["cards"]:
            card["presentation"] = {"duplicate_key": "a" * 64}
        report = compare(before, capture(row), plan_for(before))
        self.assertEqual(
            1, report["strong_matches"]["candidate"]["false_negative"]
        )
        self.assertTrue(report["visible_loss"])

    def test_a_copy_folded_in_an_open_list_is_lost_on_the_page(self):
        pool = {"moss": "irrelevant", "reed": "relevant"}
        for scores, compared in (([-11, -12], None), ([0, -9], 2)):
            row = survey(["moss", "reed"], pool, scores=scores)
            result = row["response"]["result"]
            result["comparison_visible_count"] = compared
            for card in result["search"]["cards"]:
                card["presentation"] = {"duplicate_key": "a" * 64}
            run = capture(row)
            report = compare(run, run, plan_for(run))
            turn_report = report["cases"][0]["turns"][0]
            self.assertEqual(
                {"reed": "page"}, turn_report["baseline_first_loss"]
            )

    def test_a_list_without_a_confirmed_card_stands_open(self):
        row = turn(
            {"start": "2024", "end": "2024"},
            source=condition_document(formats=["CSV"]),
        )
        result = row["response"]["result"]
        search = result["search"]
        search["relevant_count"] = 1
        result["comparison_visible_count"] = None
        row["relevance_review"] = {
            "catalog_manifest_sha256": search["catalog_manifest_sha256"],
            "judgments": {search["cards"][0]["dataset_id"]: "relevant"},
        }
        before = capture(row)
        strong = compare(before, before, plan_for(before))["strong_matches"]
        self.assertEqual(0, strong["baseline"]["false_negative"])
        self.assertEqual([], strong["changed"])

    def test_folding_the_only_hit_overrides_a_ranking_tie(self):
        pool = {"moss": "irrelevant", "reed": "relevant"}
        ids = ["moss", "reed"]
        before = capture(survey(ids, pool, scores=[0, -7]))
        after = capture(survey(ids, None, scores=[2, -7]))
        report = compare(before, after, plan_for(before))
        self.assertEqual(0, report["difference"])
        self.assertEqual("loss", report["verdict"])
        self.assertEqual(1, report["losses"])
        self.assertTrue(report["cases"][0]["turns"][0]["visible_loss"])
        self.assertIsNone(report["next_judgment"])

    def test_losing_the_last_hit_matters_when_only_one_run_has_scores(self):
        pool = {"moss": "irrelevant", "reed": "relevant"}
        before = capture(survey(["moss", "reed"], pool))
        after = capture(survey(["moss", "reed"], None, scores=[0, -9]))
        report = compare(before, after, plan_for(before))
        self.assertEqual("loss", report["verdict"])
        self.assertTrue(report["cases"][0]["turns"][0]["visible_loss"])

    def test_an_unknown_lost_card_might_have_been_the_only_hit(self):
        pool = {"moss": "irrelevant", "reed": "undetermined"}
        before = capture(survey(["reed"], pool, scores=[0]))
        after = capture(survey(["moss"], None, scores=[0]))
        report = compare(before, after, plan_for(before))
        self.assertIsNone(report["cases"][0]["turns"][0]["visible_loss"])

    def test_a_visible_unknown_can_prevent_a_loss(self):
        ids = ["moss", "reed"]
        pool = {"reed": "relevant", "moss": "undetermined"}
        before = capture(survey(ids, pool, scores=[0, -7]))
        after = capture(survey(ids, None, scores=[2, -7]))
        report = compare(before, after, plan_for(before))
        self.assertEqual("inconclusive", report["verdict"])
        self.assertEqual(1, report["next_judgment"]["rank"])
        pool["moss"] = "relevant"
        report = compare(before, after, plan_for(before))
        self.assertEqual("tie", report["verdict"])
        self.assertIsNone(report["next_judgment"])

    def test_prefix_uses_card_positions_even_after_rank_ten(self):
        ids = [f"pond-{i}" for i in range(11)]
        pool = dict.fromkeys(ids, "irrelevant")
        pool[ids[-1]] = "relevant"
        before = capture(survey(ids, pool, scores=[0] * 11))
        after = capture(survey(ids, None, scores=[0] * 10 + [-9]))
        self.assertEqual(
            "loss", compare(before, after, plan_for(before))["verdict"]
        )
        after["cases"][0]["turns"][0]["response"]["result"][
            "comparison_visible_count"
        ] = 11
        report = compare(before, after, plan_for(before))
        self.assertEqual("tie", report["verdict"])
        self.assertEqual(
            0, report["strong_matches"]["candidate"]["false_negative"]
        )

    def test_the_only_hit_is_lost_after_rank_ten_without_a_cutoff(self):
        ids = [f"pond-{i}" for i in range(11)]
        pool = dict.fromkeys(ids, "irrelevant")
        pool[ids[-1]] = "relevant"
        report = paired(ids, ids[:-1], pool)
        self.assertEqual(0, report["difference"])
        self.assertTrue(report["visible_loss"])
        self.assertEqual("loss", report["verdict"])

    def test_zero_count_and_duplicates_use_the_actual_prefix(self):
        ids = ["moss", "moss", "reed"]
        pool = {"moss": "irrelevant", "reed": "relevant"}
        before = capture(survey(ids, pool, scores=[0, 0, -7]))
        after = capture(survey(ids, None, scores=[2, 2, -7]))
        plan = plan_for(before)
        self.assertEqual("loss", compare(before, after, plan)["verdict"])
        empty = capture(survey(ids, None, scores=[-11, -11, -12]))
        # Without a strong card, the page opens the whole list.
        self.assertEqual("tie", compare(before, empty, plan)["verdict"])

    def test_same_capture_then_swap_the_hit_down_one_or_more_places(self):
        ids = ["reed", "moss", "fern", "pond"]
        pool = dict.fromkeys(ids, "irrelevant")
        pool["reed"] = "relevant"
        before = capture(survey(ids, pool))
        plan = plan_for(before)
        self.assertEqual("tie", compare(before, before, plan)["verdict"])
        for index in (1, 3):
            order = ids.copy()
            order[0], order[index] = order[index], order[0]
            after = capture(survey(order, None))
            report = compare(before, after, plan)
            self.assertEqual("loss", report["verdict"])
            self.assertAlmostEqual(
                1 / log2(index + 2) - 1, report["difference"]
            )
            self.assertEqual("win", compare(after, before, plan)["verdict"])

    def test_ask_for_the_biggest_change_then_stop_at_a_certain_win(self):
        before = ["moss", "fern", "reed"]
        after = ["pond", "moss", "fern"]
        pool = {"pond": "undetermined"}
        report = paired(before, after, pool)
        self.assertEqual("inconclusive", report["verdict"])
        self.assertEqual(
            {"case": "climate", "turn": 1, "capture": "candidate", "rank": 1},
            report["next_judgment"],
        )
        pool["pond"] = "relevant"
        report = paired(before, after, pool)
        self.assertEqual("inconclusive", report["verdict"])
        self.assertEqual("baseline", report["next_judgment"]["capture"])
        self.assertEqual(3, report["next_judgment"]["rank"])
        pool["reed"] = "irrelevant"
        report = paired(before, after, pool)
        self.assertEqual("win", report["verdict"])
        self.assertIsNone(report["next_judgment"])
        self.assertEqual(2, report["baseline_top10"]["unjudged"])

    def test_unchanged_third_cards_can_decide_opposite_swaps(self):
        first = ["reed", "moss", "fern"]
        second = ["moss", "reed", "fern"]
        one = {"reed": "relevant", "moss": "irrelevant"}
        two = one.copy()
        before = capture(survey(first, one), survey(second, two, 2))
        after = capture(survey(second, None), survey(first, None, 2))
        plan = plan_for(before)
        report = compare(before, after, plan)
        self.assertEqual("inconclusive", report["verdict"])
        self.assertAlmostEqual(-0.0714, report["lower"], places=4)
        self.assertAlmostEqual(0.0714, report["upper"], places=4)
        self.assertEqual(
            {"case": "climate", "turn": 1, "capture": "baseline", "rank": 3},
            report["next_judgment"],
        )
        for verdict in ("relevant", "irrelevant"):
            one["fern"] = verdict
            two.pop("fern", None)
            report = compare(before, after, plan)
            self.assertEqual(2, report["next_judgment"]["turn"])
            self.assertEqual(3, report["next_judgment"]["rank"])
            two["fern"] = verdict
            report = compare(before, after, plan)
            self.assertEqual("tie", report["verdict"])
            self.assertIsNone(report["next_judgment"])

    def test_smallest_worst_interval_beats_largest_rank_change(self):
        report = paired(
            ["reed", "moss", "fern", "pond"],
            ["fern", "pond", "moss", "reed"],
            {"moss": "relevant", "pond": "irrelevant"},
        )
        # Asking about reed leaves up to 0.3572, fern only 0.3203.
        self.assertEqual(3, report["next_judgment"]["rank"])

    def test_question_uses_each_conversations_share_of_the_interval(self):
        before = capture(survey(["reed"], {}), survey(["pond"], {}, 2))
        after = capture(survey(["moss"], None), survey(["pond"], None, 2))
        pool = {"reed": "relevant", "moss": "irrelevant", "pond": "irrelevant"}
        for run, ids in (
            (before, ["reed", "moss", "pond", "fern"]),
            (after, ["fern", "moss", "pond", "reed"]),
        ):
            run["cases"].append({"id": "short", "turns": [survey(ids, pool)]})
        # The long case can shrink by 1/2, the short one by 1 - 1/log2(5).
        report = compare(before, after, plan_for(before))
        self.assertEqual("short", report["next_judgment"]["case"])
        self.assertEqual(4, report["next_judgment"]["rank"])

    def test_only_off_list_judgments_can_leave_the_verdict_open(self):
        first = ["reed", "moss"]
        second = ["moss", "reed"]
        pool = {
            "reed": "relevant",
            "moss": "irrelevant",
            "fern": "undetermined",
        }
        before = capture(survey(first, pool), survey(second, pool, 2))
        after = capture(survey(second, None), survey(first, None, 2))
        report = compare(before, after, plan_for(before))
        self.assertEqual("inconclusive", report["verdict"])
        self.assertIsNone(report["next_judgment"])
        self.assertEqual("no_decisive_card", report["reason"])

    def test_request_can_point_to_a_card_leaving_the_top_ten(self):
        ids = [f"pond-{i}" for i in range(11)]
        pool = dict.fromkeys(ids[1:10], "irrelevant")
        report = paired(ids, ids[1:] + ids[:1], pool)
        self.assertEqual("baseline", report["next_judgment"]["capture"])
        self.assertEqual(1, report["next_judgment"]["rank"])
        pool[ids[0]] = "relevant"
        report = paired(ids, ids[1:] + ids[:1], pool)
        self.assertEqual("loss", report["verdict"])
        self.assertIsNone(report["next_judgment"])

    def test_votes_and_resampling_use_whole_conversations(self):
        pool = {"reed": "relevant", "moss": "irrelevant"}
        before = capture(
            survey(["moss"], pool),
            survey(["moss"], pool, 2),
            survey(["reed"], pool, 3),
        )
        after = capture(
            survey(["reed"], pool),
            survey(["reed"], pool, 2),
            survey(["moss"], pool, 3),
        )
        for run, ids in (
            (before, ["reed", "moss"]),
            (after, ["moss", "moss"]),
        ):
            for name, key in zip(["short", "same"], ids, strict=True):
                run["cases"].append(
                    {"id": name, "turns": [survey([key], pool)]}
                )
        after["cases"].reverse()
        report = compare(before, after, plan_for(before))
        # The first conversation gains two hits and loses its last one.
        self.assertEqual(
            (0, 2, 1), tuple(report[key] for key in ("wins", "losses", "ties"))
        )
        self.assertAlmostEqual(1 / 3, report["cases"][0]["difference"])
        self.assertAlmostEqual(-2 / 9, report["difference"])
        self.assertEqual(2, report["first_card"]["votes"])
        # The three draws can all be the short case or all the long case.
        self.assertEqual([-1, 1 / 3], report["bootstrap_95"])

    def test_full_pool_includes_datasets_outside_both_lists(self):
        before = capture(survey(["reed", "reed"], {"reed": "relevant"}))
        after = capture(
            survey(
                ["reed", "moss"],
                {"reed": "relevant", "moss": "relevant", "fern": "relevant"},
            )
        )
        report = compare(before, after, plan_for(before))
        ideal = 1 + 1 / log2(3) + 0.5
        self.assertAlmostEqual(1 / ideal, report["baseline_ndcg"])
        self.assertAlmostEqual((ideal - 0.5) / ideal, report["candidate_ndcg"])
        self.assertEqual(1, report["baseline_top10"]["returned"])
        self.assertEqual("win", report["verdict"])

    def test_top_ten_ignores_the_eleventh_and_counts_unknowns_once(self):
        ponds = [f"pond-{n}" for n in range(11)]
        pool = dict.fromkeys(ponds, "irrelevant")
        pool[ponds[0]] = "relevant"
        pool[ponds[1]] = "undetermined"
        del pool[ponds[2]]
        del pool[ponds[10]]
        report = paired(ponds, [ponds[0], ponds[1], ponds[1]], pool)
        self.assertEqual(0.2, report["baseline_top10"]["unjudged_fraction"])
        self.assertEqual(0.5, report["candidate_top10"]["unjudged_fraction"])
        self.assertEqual("inconclusive", report["verdict"])

    def test_an_unknown_can_reverse_a_lead(self):
        report = paired(["fern", "reed"], ["reed"], {"reed": "relevant"})
        self.assertGreater(report["difference"], 0)
        self.assertLess(report["lower"], 0)
        self.assertEqual("inconclusive", report["status"])
        self.assertEqual(
            (0, 0, 0, 1),
            tuple(
                report[key]
                for key in ("wins", "losses", "ties", "inconclusive")
            ),
        )

    def test_shared_unknown_at_same_rank_cannot_reverse_a_lead(self):
        report = paired(["fern"], ["fern", "reed"], {"reed": "relevant"})
        self.assertGreater(report["lower"], 0)
        self.assertEqual("win", report["verdict"])

    def test_all_unknown_is_not_a_tie_but_identical_rankings_are(self):
        report = paired(["fern"], ["reed"], {})
        self.assertEqual("inconclusive", report["verdict"])
        self.assertEqual(1, report["candidate_top10"]["unjudged_fraction"])
        self.assertEqual("tie", paired(["fern"], ["fern"], {})["verdict"])
        self.assertIsNone(
            paired([], [], {})["baseline_top10"]["unjudged_fraction"]
        )

    def test_cli_rejects_misaligned_or_conflicting_evidence(self):
        before = capture(survey(["reed"], {"reed": "relevant"}))
        after = capture(survey(["fern"], {"fern": "irrelevant"}))
        with tempfile.TemporaryDirectory() as directory:
            plan, first, second = (
                Path(directory) / key for key in ("plan", "first", "second")
            )
            plan.write_text(json.dumps(plan_for(before)))
            first.write_text(json.dumps(before))
            args = [
                "--plan",
                str(plan),
                "--input",
                str(first),
                "--compare",
                str(second),
            ]
            for candidate, code, verdict in (
                (after, 1, "loss"),
                (before, 0, "tie"),
            ):
                second.write_text(json.dumps(candidate))
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(code, quality.main(args))
                report = json.loads(output.getvalue())
                self.assertEqual("compared", report["status"])
                self.assertEqual(verdict, report["verdict"])
                first_card = report["first_card"]
                self.assertEqual(1, first_card["baseline"])
                self.assertEqual(1 - code, first_card["candidate"])
                self.assertEqual(code, len(first_card["losses"]))
                losses = report["cases"][0]["turns"][0]["baseline_first_loss"]
                expected = {sha256(b"reed").hexdigest(): "shown"}
                self.assertEqual(expected, losses)
                self.assertEqual(-code, report["difference"])
                self.assertNotIn("reed", output.getvalue())
            first.write_text(json.dumps(after))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(0, quality.main(args))
            first.write_text(json.dumps(before))
            for change, code in (
                (lambda row: row.pop("relevance_review"), 1),
                (lambda row: row.update(query="different"), 2),
                (
                    lambda row: row["relevance_review"]["judgments"].update(
                        reed="irrelevant"
                    ),
                    2,
                ),
                (
                    lambda row: row["relevance_review"].update(
                        catalog_manifest_sha256="c" * 64
                    ),
                    2,
                ),
            ):
                value = json.loads(json.dumps(after))
                change(value["cases"][0]["turns"][0])
                second.write_text(json.dumps(value))
                output = io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(code, quality.main(args))
                self.assertNotIn("reed", output.getvalue())
                self.assertNotIn("different", output.getvalue())
                if value["cases"][0]["turns"][0]["query"] == "different":
                    self.assertEqual(
                        [{"case": "climate", "turn": 1}],
                        json.loads(output.getvalue())["changed_questions"],
                    )
