"""The queries of the product dashboards, on invented counters."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import yaml

from depositarai.api.conversation.planning import PlannerRetry
from depositarai.operations.shared import kubernetes_yaml
from tests.deployment.observability.chart import (
    HELM,
    chart_files,
    command,
    render,
)

PROMTOOL = shutil.which("promtool")


@unittest.skipUnless(HELM and PROMTOOL, "offline Helm and promtool needed")
class ProductDashboardTests(unittest.TestCase):
    def setUp(self):
        result = render()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.files = chart_files(kubernetes_yaml.objects(result.stdout))
        self.panels = self.panels_of("product.json")

    def panels_of(self, name):
        panels = json.loads(self.files[name])["panels"]
        return {panel["id"]: panel for panel in panels}

    def test_first_scrapes_and_resets(self):
        series = [
            ("turns_total", 'search_kind="text"', "1x60"),
            ("turns_total", 'search_kind="plain"', "_x57 1x2"),
            ("turns_total", 'search_kind="condition_edit"', "4x57 0 1x1"),
            ("turns_total", 'search_kind="none"', "1x60"),
            (
                "planner_retries_total",
                f'retry="{PlannerRetry.UNREADABLE}"',
                "_x59 1",
            ),
            ("overviews_total", 'outcome="shown"', "_x57 1x2"),
            (
                "model_replies_total",
                'stage="conversation_plan",outcome="cut_at_limit"',
                "_x59 1",
            ),
            (
                "model_replies_total",
                'stage="conversation_plan",outcome="used"',
                "4x57 0 1x1",
            ),
        ]
        checks = [
            (1, 0, [("{}", 2)]),
            (1, 1, [("{}", 2)]),
            (
                1,
                2,
                [
                    ('{search_kind="text"}', 0),
                    ('{search_kind="plain"}', 1),
                    ('{search_kind="condition_edit"}', 1),
                ],
            ),
            (10, 0, [("{" + f'retry="{PlannerRetry.UNREADABLE}"' + "}", 1)]),
            (11, 0, [('{outcome="shown"}', 1)]),
            (
                14,
                0,
                [
                    ('{stage="conversation_plan",outcome="cut_at_limit"}', 1),
                    ('{stage="conversation_plan",outcome="used"}', 1),
                ],
            ),
        ]
        self.check_queries(series, checks, counts=True)

    def test_a_first_refusal_or_click_counts(self):
        series = [
            (
                "turns_total",
                'outcome="rejected",refusal="off_topic"',
                "_x59 1",
            ),
            ("interactions_total", 'action="helpful"', "1x60"),
            ("interactions_total", 'action="not_helpful"', "_x59 1"),
            ("interactions_total", 'action="result_click"', "_x57 1x2"),
            ("feedback_replaced_total", 'action="helpful"', "_x59 1"),
            ("feedback_replaced_total", 'action="not_relevant"', "_x59 1"),
        ]
        checks = [
            (2, 0, [('{refusal="off_topic"}', 1)]),
            (
                7,
                0,
                [
                    ('{action="helpful"}', -1),
                    ('{action="not_helpful"}', 1),
                    ('{action="result_click"}', 1),
                    ('{action="not_relevant"}', -1),
                ],
            ),
        ]
        self.check_queries(series, checks, counts=True)

    def test_the_first_requests_from_a_country_count(self):
        self.panels = self.panels_of("country.json")
        series = [
            ("country_requests_total", 'country="TW"', "1x60"),
            ("country_requests_total", 'country="JP"', "_x59 3"),
        ]
        checks = [
            (1, 0, [('{country="TW"}', 0), ('{country="JP"}', 3)]),
            (2, 0, [('{country="TW"}', 1), ('{country="JP"}', 3)]),
        ]
        self.check_queries(series, checks, counts=True)

    def test_crowded_hour_counts_each_source_once(self):
        series = [
            ("defense_requests_count", 'defense="quota_network"', "0+2x60"),
            ("defense_requests_count", 'defense="quota_global"', "0+1x60"),
            ("defense_requests_count", 'defense="quota_individual"', "0+3x60"),
            ("app_defense_requests_total", 'defense="busy"', "_x59 1"),
            (
                "app_defense_requests_total",
                'defense="fair_queue_rate"',
                "0+1x60",
            ),
            ("turns_total", 'search_kind="plain"', "_x57 1x2"),
            ("turns_total", 'search_kind="text"', "0+1x60"),
        ]
        self.check_queries(
            series,
            [
                (12, index, [("{}", count)])
                for index, count in enumerate((120, 60, 1, 1))
            ],
            counts=True,
        )

    def test_a_new_entry_pod_counts_from_its_zero(self):
        series = [
            ("defense_requests_count", f'pod="{pod}",defense="{name}"', values)
            for name in ("quota_network", "quota_global")
            for pod, values in (("old", "7x58"), ("new", "_x58 0 4x1"))
        ]
        self.check_queries(
            series, [(12, 0, [("{}", 4)]), (12, 1, [("{}", 4)])], counts=True
        )

    def test_the_first_search_counts_in_the_times(self):
        series = [
            (f"{name}_bucket", f'le="{bound}"', values)
            for name in (
                "turn_duration_seconds",
                "planner_queue_ms",
                "planner_service_ms",
            )
            for bound, values in (
                ("1", "_x59 0"),
                ("2", "_x59 1"),
                ("+Inf", "_x59 1"),
            )
        ]
        self.check_queries(
            series,
            [
                (6, 0, [("{}", 1.5)]),
                (6, 1, [("{}", 1.95)]),
                (9, 0, [("{}", 1.95)]),
                (9, 1, [("{}", 1.95)]),
            ],
        )

    def test_quality_shares_exclude_old_and_unmeasured_samples(self):
        series = [
            ("turns_total", 'quality="results"', "0+10x60"),
            ("turns_total", 'search_kind="plain",quality="na"', "0+5x60"),
            ("turns_total", 'search_kind="text",quality="zero"', "0+1x60"),
            (
                "turns_total",
                'search_kind="condition_edit",quality="weak_only"',
                "0+1x60",
            ),
            ("turns_total", 'search_kind="text",quality="results"', "0+2x60"),
        ]
        self.check_queries(
            series, [(4, 0, [("{}", 0.25)]), (4, 1, [("{}", 0.25)])]
        )

    def check_queries(self, series, checks, *, counts=False):
        queries = []
        for panel, index, expected in checks:
            expr = self.panels[panel]["targets"][index]["expr"]
            # increase extrapolates to the edges of its time window.
            queries.append(
                {
                    "expr": f"round({expr})" if counts else expr,
                    "eval_time": "1h",
                    "exp_samples": [
                        {"labels": labels, "value": value}
                        for labels, value in expected
                    ],
                }
            )
        path = (
            Path(self.enterContext(tempfile.TemporaryDirectory()))
            / "queries.yaml"
        )
        path.write_text(
            yaml.safe_dump(
                {
                    "tests": [
                        {
                            "interval": "1m",
                            "input_series": [
                                {
                                    "series": f"depositar_{name}{{{labels}}}",
                                    "values": values,
                                }
                                for name, labels, values in series
                            ],
                            "promql_expr_test": queries,
                        }
                    ]
                }
            )
        )
        result = command(PROMTOOL, "test", "rules", str(path))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
