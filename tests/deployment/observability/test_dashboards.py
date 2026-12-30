"""What the dashboards show, and the log lines that they count."""

import json
import re
from typing import get_args

from depositarai.api.conversation.planning import PlannerRetry
from depositarai.http_server.app_events import OverviewOutcome

from .chart import RenderedChart


class DashboardTests(RenderedChart):
    def test_defense_events_and_model_deadlines_are_visible(self):
        collector = self.files["config.alloy"]
        self.assertIn("Cumulative count by defense event", collector)
        defenses = json.loads(self.files["defenses.json"])
        self.assertIn("passed", defenses["description"])
        product = json.loads(self.files["product.json"])
        (calls,) = (
            panel
            for panel in product["panels"]
            if "depositar_model_call_elapsed_seconds" in str(panel["targets"])
        )
        self.assertIn("deadline", calls["title"])
        self.assertIn("depositar_model_limit_seconds", str(calls["targets"]))
        (replies,) = product["panels"][-1]["targets"]
        self.assertIn("depositar_model_replies_total", replies["expr"])
        self.assertIn("sum by (stage, outcome)", replies["expr"])
        self.assertEqual("{{stage}} {{outcome}}", replies["legendFormat"])

    def test_dashboard_json_and_private_data_paths(self):
        for file in ("product.json", "country.json", "defenses.json"):
            dashboard = json.loads(self.files[file])
            panels = dashboard["panels"]
            self.assertEqual(len({p["id"] for p in panels}), len(panels))
            for panel in panels:
                for target in panel["targets"]:
                    self.assertEqual(
                        target["datasource"]["uid"], "observability-metrics"
                    )
                    self.assertNotRegex(
                        target["expr"], r"client_ip|question_raw|session_id"
                    )
        self.assertIn(
            "depositar_country_requests_total", self.files["country.json"]
        )
        self.assertIn("observability-access", self.files["datasources.yaml"])
        collector = self.with_countries()["config.alloy"]
        self.assertIn('db = "/geoip/country.mmdb"', collector)
        access = collector.split('loki.process "access"')[1].split(
            'loki.process "quality_metrics"'
        )[0]
        for labels in (
            "event",
            "country_requests_total",
            "access_events_total",
        ):
            self.assertIn(labels, access)
        self.assertEqual(
            set(
                re.findall(r"stage.label_keep\s*{\s*values = (\[.*\])", access)
            ),
            {'["job", "event", "country"]'},
        )
        self.assertNotIn("stage.output", collector)

    def test_searches_include_changed_conditions_and_plain_results(self):
        panel = json.loads(self.files["product.json"])["panels"][0]
        total, _, split = panel["targets"]
        self.assertIn(
            'search_kind=~"text|condition_edit|plain"', total["expr"]
        )
        self.assertNotIn("quality", total["expr"])
        self.assertEqual(
            total["expr"].replace("sum(", "sum by (search_kind) ("),
            split["expr"],
        )
        collector = self.files["config.alloy"]
        self.assertIn('has_search = "to_string(has_search)"', collector)
        self.assertIn('search_kind = "search_kind"', collector)

    def test_crowded_hour_uses_four_distinct_counts(self):
        panels = json.loads(self.files["product.json"])["panels"]
        panel = next(p for p in panels if p["id"] == 12)
        selectors = (
            'depositar_defense_requests_count{defense="quota_network"}',
            'depositar_defense_requests_count{defense="quota_global"}',
            'depositar_app_defense_requests_total{defense="busy"}',
            'depositar_turns_total{search_kind="plain"}',
        )
        for target, selector in zip(panel["targets"], selectors, strict=True):
            expr = target["expr"]
            self.assertIn(f"increase({selector}[1h])", expr)
            self.assertNotIn("fair_queue_rate", expr)
            if "_total" in selector:
                self.assertIn(f"unless {selector} offset 1h", expr)
        self.assertEqual(len({t["refId"] for t in panel["targets"]}), 4)

    def test_each_panel_counts_a_first_value_or_says_that_it_does_not(self):
        for file in ("product.json", "country.json", "defenses.json"):
            for panel in json.loads(self.files[file])["panels"]:
                for target in panel["targets"]:
                    with self.subTest(file, panel=panel["title"]):
                        self.check_first_values(panel, target["expr"])

    def check_first_values(self, panel, expr):
        for selector, window in re.findall(
            r"(?:rate|increase)\((depositar_[^\[]+)\[([^\]]+)\]\)", expr
        ):
            # These totals begin at 0.
            if selector.startswith("depositar_defense_requests_count"):
                continue
            first = (
                f"(first_over_time({selector}[{window}]) "
                f"unless {selector} offset {window} "
            )
            if first not in expr:
                self.assertIn(
                    "The first turn of each kind is missing",
                    panel.get("description", ""),
                )

    def test_quality_shares_exclude_old_samples_and_unmeasured_searches(self):
        panels = json.loads(self.files["product.json"])["panels"]
        panel = next(p for p in panels if p["id"] == 4)
        for target in panel["targets"]:
            expr = target["expr"]
            self.assertEqual(
                2, expr.count('search_kind=~"text|condition_edit|plain"')
            )
            self.assertIn('quality!="na"', expr)

    def test_summaries_reach_qa_and_only_outcomes_reach_metrics(self):
        collector = self.files["config.alloy"].replace(r"\"", '"')
        qa = collector.split('loki.process "access"', 1)[0]
        kept = "turn|turn_refused|overview|feedback|result_click"
        self.assertIn(f'event!~"{kept}|shared_search_failed"', qa)
        overview = collector.split('source="bff",event="overview"', 1)[1]
        overview = overview.split('source="bff",event="turn"', 1)[0]
        self.assertIn('values = ["outcome"]', overview)
        self.assertIn(
            'outcome=~"' + "|".join(get_args(OverviewOutcome)) + '"',
            overview,
        )
        self.assertNotIn("session_id", overview)
        self.assertNotIn("request_id", overview)
        self.assertIn("depositar_overviews_total", self.files["product.json"])

    def test_planner_metrics_use_only_api_turns_and_fixed_reasons(self):
        collector = self.files["config.alloy"].replace(r"\"", '"')
        turns = collector.split('source="api",event="turn"', 1)[1]
        turns = turns.split('source="bff",event="turn"', 1)[0]
        for field in ("queue_ms", "service_ms"):
            self.assertIn("model_calls.planner." + field, turns)
            self.assertIn(
                "depositar_planner_" + field, self.files["product.json"]
            )
        self.assertIn('values = ["retry"]', turns)
        self.assertIn('retry=~"' + "|".join(PlannerRetry) + '"', turns)
        self.assertNotIn("request_id", turns)
        self.assertNotIn("session_id", turns)

    def test_edge_abuse_signal_reaches_the_access_counter(self):
        access = (
            self.files["config.alloy"]
            .split('loki.process "access"', 1)[1]
            .split('loki.process "quality_metrics"', 1)[0]
        )
        before_counter = access.split('name = "access_events_total"', 1)[0]
        selectors = before_counter.replace(r"\"", '"')
        (allowed,) = re.findall(
            r'job="public-edge",event!~"([^"]+)"}', selectors
        )
        (counted,) = re.findall(r'\{event=~"([^"]+)"}', selectors)
        self.assertIn("abuse_signal", allowed.split("|"))
        self.assertIn("abuse_signal", counted.split("|"))

    def test_defense_dashboard_totals_use_the_selected_window(self):
        dashboard = json.loads(self.files["defenses.json"])
        (window,) = dashboard["templating"]["list"]
        self.assertEqual(window["query"].split(","), ["1h", "24h", "7d"])
        self.assertEqual(window["name"], "window")
        self.assertEqual(len(dashboard["panels"]), 5)
        for panel in dashboard["panels"]:
            self.assertIn(
                panel["fieldConfig"]["defaults"]["unit"],
                {"suffix: requests", "suffix: events"},
            )
            for target in panel["targets"]:
                self.assertTrue(target["instant"])
                self.assertFalse(target["range"])
                self.assertIn("[${window}]", target["expr"])
