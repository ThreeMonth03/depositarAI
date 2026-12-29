"""Exercise the product's event schemas through the rendered Alloy pipeline."""

import asyncio
import json
import os
import re
import shutil
import tempfile
import time
import unittest
from collections import Counter
from io import StringIO
from pathlib import Path
from socket import SOCK_DGRAM, socket
from string import Template
from unittest.mock import patch
from urllib.parse import urlencode

import yaml

from depositarai.api.conversation.engine import (
    ConversationEngine,
)
from depositarai.api.conversation.planning import PlannerRetry
from depositarai.api.conversation.wire.types import TurnRequest
from depositarai.api.shared.config import Settings
from depositarai.http_server.app_events import (
    AppEventSink,
    InteractionEvent,
    OverviewEvent,
    TurnEvent,
)
from depositarai.operations.deployment.entry_settings import (
    enable_country_observations,
)
from depositarai.operations.shared import kubernetes_yaml
from tests.deployment.observability.chart import (
    CHART,
    HELM,
    chart_files,
    command,
    render,
)
from tests.deployment.observability.retention import (
    assert_loki_retention,
    assert_prometheus_retention,
)
from tests.integration.observability.abuse_fixture import (
    ALLOY,
    HOST,
    LOKI,
    SECOND,
    AbuseAlertFixture,
    request,
)
from tests.integration.public_entry.challenge_plan import render_plan
from tests.support.conversation_http import CLOCK
from tests.support.dataset_fixtures import ConversationFixture

PROMTOOL = shutil.which("promtool")
EDGE_TOTALS = {
    "challenge_issued": 3,
    "challenge_failed": 2,
    "challenge_passed": 1,
    "challenge_rejected": 2,
    "challenge_retry": 1,
    "challenge_error": 1,
    "blocked_requests": 8,
    "edge_rate": 7,
    "anubis_rate": 1,
    "edge_unavailable": 2,
}
ENTRY_TOTALS = {
    "quota_individual": 2,
    "quota_network": 4,
    "quota_global": 3,
    "quota_unknown": 1,
    "entry_rate_network": 6,
    "entry_rate_address": 3,
}
REFUND_TOTALS = {"refund_key_mismatch": 1, "refund_unconfirmed": 2}
APP_TOTALS = {
    "busy": 1,
    "unavailable": 1,
    "upstream_503": 1,
    "bff_quota": 2,
    "fair_queue_rate": 1,
    "fair_queue_rate_visitor": 1,
    "fair_queue_rate_network": 1,
}


def app_records(source, events):
    output = StringIO()
    # Fill the bounded queue before starting the writer to emit one drop.
    sink = AppEventSink(source, stream=output, capacity=len(events))
    for event in [*events, events[-1]]:
        sink.submit(event)
    with sink.running():
        sink.queue.join()
    return [json.loads(line) for line in output.getvalue().splitlines()]


class SilentAnswerModel(ConversationFixture):
    async def call(self, operation, payload, timeout):
        if operation in {"conversation_plan", "conversation_second_opinion"}:
            async with asyncio.timeout(timeout):
                await asyncio.Future()
        return await super().call(operation, payload, timeout)


def search_record(backend, status):
    """Search once, and return what the website writes into its log."""
    settings = Settings(
        "a" * 40, "b" * 64, Path("/catalog"), Path("/unused"), True, 20
    )
    question = "氣候"
    conversation = "depositarai.api.conversation"
    with (
        patch(f"{conversation}.planning.PLAN_TIMEOUT_S", 0.01),
        patch(f"{conversation}.second_opinion.SECOND_OPINION_TIMEOUT_S", 0.01),
    ):
        reply = asyncio.run(
            ConversationEngine(settings, backend).turn(
                TurnRequest(query=question, context=CLOCK), "3" * 32
            )
        )
    event = TurnEvent("3" * 32, "4" * 64, question)
    event.returned(reply)
    record = app_records("bff", [event])[0]
    if record["status"] != status:
        raise AssertionError(f"{record['status']} instead of {status}")
    return record


def edge_record(config, name, **fields):
    format_pattern = rf"log_format {name} escape=json\s+([^;]+);"
    (definition,) = re.findall(format_pattern, config)
    template = Template("".join(re.findall(r"'([^']*)'", definition)))
    return json.loads(template.substitute(fields))


def edge_records(case, opt_in, request_id):
    config = render_plan(observability_access=opt_in)["assets"][
        "antibot-nginx.conf"
    ]
    decisions = (
        ("abuse_signal", "repeated_query", 0),
        ("abuse_block_started", "invalid_pass", 600),
    )
    for directive in ("abuse_block", "abuse_sampled", "abuse_check"):
        case.assertEqual(
            config.count(f"access_log /dev/stdout {directive} if="), 1
        )
    case.assertEqual(
        config.count("access_log /dev/stdout abuse_traffic"), int(opt_in)
    )
    shared = {"audit_id": request_id, "audit_route": "turn"}
    yield from (
        edge_record(
            config,
            "abuse_block",
            audit_id=request_id,
            abuse_decision_event=event,
            abuse_rule=rule,
            abuse_subject="b" * 32,
            abuse_block_ttl=ttl,
        )
        for event, rule, ttl in decisions
    )
    yield edge_record(
        config,
        "abuse_sampled",
        **shared,
        audit_event="rate_limit",
        audit_log_source="b" * 32,
        audit_status=429,
        audit_duration_ms=5,
        abuse_sample=33,
        abuse_rejected=0,
    )
    if opt_in:
        yield edge_record(
            config,
            "abuse_traffic",
            **shared,
            audit_status=429,
            remote_addr="192.0.2.1",
            http_user_agent="collector-fixture",
            audit_event="rate_limit",
            audit_check_event="",
            abuse_sample=33,
        )


def gateway_records(request_id):
    config = yaml.safe_load(render_plan()["assets"]["config.yaml"])
    nginx = config["nginx_config"]["http_configuration_snippet"]
    return [
        edge_record(
            nginx,
            "depositar_abuse",
            audit_event=event,
            audit_id=request_id,
            audit_route="turn",
            depositar_audit_source="c" * 32,
            audit_status=status,
            audit_duration_ms=4,
            audit_upstream_id="",
            depositar_audit_sample=1,
        )
        for event, status in (
            ("quota", 429),
            ("rate_limit", 429),
            ("challenge_failed", 403),
            ("upstream_503", 503),
            ("unavailable", 502),
        )
    ]


def loki_records(port, start):
    params = urlencode(
        {"query": '{job=~".+"}', "start": start, "end": time.time_ns()}
    )
    status, raw = request(port, "/loki/api/v1/query_range?" + params)
    if status != 200:
        raise AssertionError(raw)
    return Counter(
        (stream["stream"]["job"], line)
        for stream in json.loads(raw)["data"]["result"]
        for _, line in stream["values"]
    )


def record_counts(records):
    return Counter(
        (job, json.dumps(event))
        for job, events in records.items()
        for event in events
    )


def metric_samples(raw, name):
    return {
        tuple(sorted(re.findall(r'(\w+)="([^"]*)"', labels))): float(value)
        for labels, value in re.findall(
            rf"^{name}(?:\{{([^\n]*)\}})? (\S+)$", raw, re.M
        )
    }


def snapshot_records(totals):
    return [
        {"event": "defense_count", "defense": defense, "total": value}
        for defense, total in totals.items()
        for value in (0, total)
    ]


def defense_records(case, request_id):
    def audit(event, status, route="turn"):
        return {"event": event, "status": status, "route": route}

    turns = [
        TurnEvent(
            request_id,
            "4" * 64,
            "Synthetic question",
            status="rejected",
            reason=reason,
        )
        for reason in ("unsafe", "off_topic", "synthetic_other")
    ]
    return {
        "public-edge": [
            *edge_records(case, False, request_id),
            *snapshot_records({**EDGE_TOTALS, "unlisted_fixture": 5}),
        ],
        "public-entry": [
            *gateway_records(request_id),
            *snapshot_records(ENTRY_TOTALS | REFUND_TOTALS),
        ],
        "web": [
            *app_records("bff", turns),
            {
                **audit("rate_limit", 429, "overview"),
                "admission_scope": "visitor",
            },
            audit("rate_limit", 200, "overview"),
            audit("busy", 429),
            audit("upstream_503", 503),
            audit("request", 503),
            audit("request", 503, "health"),
            audit("quota", 410),
            audit("session_capacity", 429, "session"),
        ],
        "web-nginx": [audit("upstream_503", 502)],
        "conversation-api": [
            {**audit("rate_limit", 429), "admission_scope": "network"},
            audit("rate_limit", 429),
        ],
    }


def defense_expectations():
    return (
        (
            {
                "defense": {
                    k: v
                    for k, v in EDGE_TOTALS.items()
                    if k.startswith("challenge_")
                }
            },
            {"": {"": 1}},
        ),
        (
            {
                "defense": {
                    **ENTRY_TOTALS,
                    "edge_rate": 7,
                    "anubis_rate": 1,
                }
            },
            {
                "defense": {
                    "bff_quota": 2,
                    "fair_queue_rate": 1,
                    "fair_queue_rate_visitor": 1,
                    "fair_queue_rate_network": 1,
                }
            },
        ),
        (
            {"event": {"abuse_block_started": 1, "abuse_signal": 1}},
            {"": {"": 8}},
        ),
        (
            {"defense": {"busy": 1, "unavailable": 1, "upstream_503": 1}},
            {"event": {"upstream_503": 1, "unavailable": 1}},
            {"": {"": 2}},
        ),
        ({"refusal": {"unsafe": 1, "off_topic": 1, "other": 1}},),
    )


def promql_series(metrics):
    series = []
    for name, samples in metrics.items():
        for labels, value in samples.items():
            selector = ",".join(
                f"{key}={json.dumps(val)}" for key, val in labels
            )
            # Three bursts, two days, twelve hours and thirty minutes ago.
            # Log-derived counters first appear with a nonzero value.
            baseline = (
                "0" if name == "depositar_defense_requests_count" else "_"
            )
            series.append(
                {
                    "series": f"{name}{{{selector}}}",
                    "values": (
                        f"{baseline}x3599 {value}x1079 "
                        f"{2 * value}x344 {3 * value}x15"
                    ),
                }
            )
    return series


def promql_expectations(dashboard):
    queries = []
    for panel, expectations in zip(
        dashboard["panels"], defense_expectations(), strict=True
    ):
        for target, expected in zip(
            panel["targets"], expectations, strict=True
        ):
            ((label, rows),) = expected.items()
            for factor, window in enumerate(("1h", "24h", "7d"), 1):
                expr = target["expr"].replace("${window}", window)
                queries.append(
                    {
                        "expr": f"round({expr})",
                        "eval_time": "7d",
                        "exp_samples": [
                            {
                                "labels": "{" + f'{label}="{key}"' + "}"
                                if label
                                else "{}",
                                "value": value * factor,
                            }
                            for key, value in rows.items()
                        ],
                    }
                )
    return queries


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


@unittest.skipUnless(
    ALLOY and LOKI and HELM, "local Alloy, Loki and Helm needed"
)
class ProducerCollectorTests(unittest.TestCase):
    def rendered_fixture(self, *, country=False):
        country_db = Path(os.environ["OBSERVABILITY_FIXTURE_MMDB"]).resolve(
            strict=True
        )
        result = render("--set", f"collectCountry={str(country).lower()}")
        self.assertEqual(result.returncode, 0, result.stderr)
        items = list(kubernetes_yaml.objects(result.stdout))
        assert_prometheus_retention(self, items, "13926MB")
        for layer in ("qa", "access"):
            assert_loki_retention(self, items, layer)
        files = next(
            obj["data"]
            for obj in items
            if obj["kind"] == "ConfigMap" and "config.alloy" in obj["data"]
        )
        country_config = next(
            (
                obj["data"]["country.alloy"]
                for obj in items
                if obj["kind"] == "ConfigMap"
                and "country.alloy" in obj["data"]
            ),
            None,
        )
        fixture = AbuseAlertFixture(
            self,
            collector=files["config.alloy"],
            country_db=country_db,
            country=country_config,
        )
        fixture.defense_dashboard = json.loads(files["defenses.json"])
        return fixture

    @unittest.skipUnless(PROMTOOL, "local promtool needed")
    def test_defense_dashboard_queries(self):
        fixture = self.rendered_fixture()
        start = fixture.end - SECOND
        for job, entries in defense_records(self, "3" * 32).items():
            fixture.push(
                [(start + i, event) for i, event in enumerate(entries)], job
            )

        metrics = self.defense_metric_samples(fixture)
        path = (
            Path(self.enterContext(tempfile.TemporaryDirectory()))
            / "queries.yaml"
        )
        path.write_text(
            yaml.safe_dump(
                {
                    "tests": [
                        {
                            "interval": "2m",
                            "input_series": promql_series(metrics),
                            "promql_expr_test": promql_expectations(
                                fixture.defense_dashboard
                            ),
                        }
                    ],
                }
            )
        )
        result = command(PROMTOOL, "test", "rules", str(path))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_model_that_hangs_raises_the_alarm_for_plain_results(self):
        fixture = self.rendered_fixture()
        file = yaml.safe_load(
            (CHART / "files/product-health-alerts.yaml").read_text()
        )
        rule = next(
            rule
            for rule in file["groups"][0]["rules"]
            if rule["uid"] == "depositar-plain-results"
        )
        silent = SilentAnswerModel()
        plain = search_record(silent, "degraded")
        self.assertEqual(plain["reason"], "plan_unavailable")
        queued = plain | {"reason": "none"}
        # The scope model can still refuse a question.
        silent.scope = {"decision": "out_of_scope"}
        refused = search_record(silent, "rejected")
        found = search_record(ConversationFixture(), "ok")
        # A change of conditions works without the answer model.
        edit = found | {"input_kind": "condition_edit"}
        minute = 60 * SECOND
        # Minutes before the end. A quiet hour, then midday: twelve searches
        # work, and then the answer model hangs.
        records = [
            *((m, plain) for m in (58, 55)),
            *((m, found) for m in range(18, 30)),
            *((m, plain) for m in range(1, 11)),
            *((m, queued) for m in (11, 12)),
            *((m, edit) for m in range(1, 30)),
            *((m, refused) for m in range(1, 13)),
        ]
        fixture.push(
            [
                (fixture.end - m * minute + i, record)
                for i, (m, record) in enumerate(records)
            ],
            "web",
        )

        def value(minutes):
            rows = fixture.query(rule, fixture.end - minutes * minute)
            return {labels["cause"]: count for labels, count in rows}

        # All records have arrived when the newest one counts.
        fixture.wait_for(lambda: value(0) == {"planner": 10, "queue": 2})
        # Two searches, both with plain results.
        self.assertEqual(value(50), {})
        # Three and more, but most searches still work.
        self.assertEqual(value(9), {})

    def test_edge_turn_metric_counts_only_outer_edge_completions(self):
        fixture = self.rendered_fixture()
        config = render_plan()["assets"]["antibot-nginx.conf"]

        def completion(status, event, route="turn"):
            return edge_record(
                config,
                "abuse_sampled",
                audit_id="3" * 32,
                audit_route=route,
                audit_event=event,
                audit_log_source="",
                audit_status=status,
                audit_duration_ms=5,
                abuse_sample=1,
                abuse_rejected=0,
            )

        unavailable = completion(503, "unavailable")
        entries = [
            completion(200, "request"),
            unavailable,
            completion(500, "unavailable", route="overview"),
            completion(429, "rate_limit"),
            {**unavailable, "event": "edge_traffic"},
            {k: v for k, v in unavailable.items() if k != "sample_count"},
            completion(502, "unavailable"),
        ]
        start = fixture.end - SECOND
        fixture.push([(start + i, row) for i, row in enumerate(entries)])
        fixture.push([(start, unavailable)], "public-entry")

        def counts():
            status, raw = request(fixture.metrics, "/metrics")
            self.assertEqual(status, 200)
            return {
                dict(labels)["status_class"]: value
                for labels, value in metric_samples(
                    raw.decode(), "depositar_edge_turn_responses_total"
                ).items()
            }

        fixture.wait_for(lambda: counts().get("5", 0) >= 2)
        self.assertEqual(counts(), {"2": 1, "5": 2})

    def defense_metric_samples(self, fixture):
        amounts = {
            "depositar_defense_requests_count": sum(EDGE_TOTALS.values())
            + sum(ENTRY_TOTALS.values())
            + sum(REFUND_TOTALS.values()),
            "depositar_app_defense_requests_total": sum(APP_TOTALS.values()),
            "depositar_access_events_total": 8,
            "depositar_turns_total": 3,
        }

        def snapshot():
            status, raw = request(fixture.metrics, "/metrics")
            self.assertEqual(status, 200)
            return {
                name: metric_samples(raw.decode(), name) for name in amounts
            }

        fixture.wait_for(
            lambda: all(
                sum(samples.values()) >= amounts[name]
                for name, samples in snapshot().items()
            )
        )
        metrics = snapshot()
        for name, expected in amounts.items():
            samples = metrics[name]
            self.assertEqual(sum(samples.values()), expected, samples)
            if name in (
                "depositar_defense_requests_count",
                "depositar_app_defense_requests_total",
            ):
                for labels in samples:
                    self.assertEqual(
                        dict(labels).keys(),
                        {"job", "defense", "component_id", "component_path"},
                    )
        return metrics

    def test_country_observations_are_counted_without_retaining_records(self):
        remote = "81.2.69.142"  # GB in the pinned synthetic test database.
        fixture = self.rendered_fixture(country=True)
        edge = enable_country_observations(
            render_plan()["assets"]["antibot-nginx.conf"],
            "fixture-obs-country.observability.svc",
        )
        self.assertIn(
            "syslog:server=fixture-obs-country.observability.svc", edge
        )
        self.assertNotIn("access_log /dev/stdout abuse_traffic", edge)
        start = time.time_ns() - 24 * 3600 * SECOND
        with socket(type=SOCK_DGRAM) as sender:
            for address in (remote, remote, "-"):
                packet = f"<190>Dec 16 12:00:00 fixture country: {address}"
                sender.sendto(packet.encode(), (HOST, fixture.country_port))

        def counts():
            _, raw = request(fixture.metrics, "/metrics")
            return metric_samples(
                raw.decode(), "depositar_country_requests_total"
            )

        def labels(country):
            return (
                ("component_id", "loki.process.country"),
                ("component_path", "/"),
                ("country", country),
                ("job", "public-edge-country"),
            )

        expected = {labels("GB"): 2, labels("private/unknown"): 1}
        fixture.wait_for(lambda: counts() == expected)
        self.assertEqual(loki_records(fixture.loki, start), Counter())
        self.assertEqual(loki_records(fixture.qa, start), Counter())

    def test_searches_include_changed_conditions_and_plain_results(self):
        fixture = self.rendered_fixture()
        rows = [
            TurnEvent(
                "1" * 32,
                "4" * 64,
                "Water",
                status="ok",
                has_search=True,
                relevant_count=1,
                dataset_ids=["one"],
            ),
            TurnEvent(
                "2" * 32,
                "4" * 64,
                None,
                status="ok",
                has_search=True,
                relevant_count=0,
            ),
            TurnEvent(
                "3" * 32,
                "4" * 64,
                "Water",
                status="degraded",
                has_search=True,
                dataset_ids=["one"],
            ),
            TurnEvent(
                "4" * 32, "4" * 64, "Water", status="ok", reason="agent_answer"
            ),
        ]
        records = app_records("bff", rows)
        # The previous website had scope_outcome but no has_search field.
        old = {**records[0], "request_id": "5" * 32}
        del old["has_search"]
        records.append(old)
        start = fixture.end - SECOND
        fixture.push(
            [(start + i, row) for i, row in enumerate(records)], "web"
        )

        def counts():
            status, raw = request(fixture.metrics, "/metrics")
            self.assertEqual(200, status)
            return {
                (dict(labels)["search_kind"], dict(labels)["quality"]): value
                for labels, value in metric_samples(
                    raw.decode(), "depositar_turns_total"
                ).items()
            }

        fixture.wait_for(lambda: sum(counts().values()) == 5)
        self.assertEqual(
            {
                ("text", "results"): 2,
                ("condition_edit", "zero"): 1,
                ("plain", "na"): 1,
                ("none", "na"): 1,
            },
            counts(),
        )

    def test_producer_records_reach_their_retention_layer_once(self):
        for country in (False, True):
            with self.subTest(country=country):
                self.check_producer_records(country)

    def check_producer_records(self, country):
        fixture = self.rendered_fixture(country=country)
        request_id = "3" * 32
        session_id = "4" * 64
        turn = TurnEvent(
            request_id,
            session_id,
            "Example question",
            turn_version=2,
            status="ok",
            dataset_ids=["fixture-dataset"],
            relevant_count=1,
            duration_ms=250,
        )
        web = app_records(
            "bff",
            [
                turn,
                OverviewEvent("5" * 32, session_id, 2, "shown", {"kept": 1}),
                InteractionEvent(
                    request_id,
                    session_id,
                    2,
                    "helpful",
                    None,
                    None,
                    "not_helpful",
                ),
                InteractionEvent(
                    request_id,
                    session_id,
                    2,
                    "result_click",
                    "fixture-dataset",
                    1,
                ),
            ],
        )
        turn.planner_retry_reason = PlannerRetry.UNREADABLE
        turn.model_calls = {
            "planner": {"attempts": 2, "queue_ms": 12, "service_ms": 700}
        }
        api = app_records("api", [turn])
        edge = list(edge_records(self, True, request_id))
        self.assertEqual(
            edge[:-1], list(edge_records(self, False, request_id))
        )
        entry = gateway_records(request_id)
        advisory = {"event": "unlisted_fixture", "request_id": request_id}
        records = {
            "web": web,
            "conversation-api": api,
            "public-edge": [*edge, {**edge[-1], "route": "health"}, advisory],
            "public-entry": entry,
        }
        start = fixture.end - SECOND
        for job, entries in records.items():
            fixture.push(
                [(start + i, event) for i, event in enumerate(entries)], job
            )

        for port, expected in (
            (
                fixture.qa,
                record_counts(
                    {
                        "web": [
                            e for e in web if e["event"] != "app_event_drops"
                        ],
                        "conversation-api": [
                            e for e in api if e["event"] == "turn"
                        ],
                    }
                ),
            ),
            (
                fixture.loki,
                record_counts({"public-edge": edge, "public-entry": entry}),
            ),
        ):
            fixture.wait_for(
                lambda: loki_records(port, start).total() >= expected.total()
            )
            self.assertEqual(loki_records(port, start), expected)

        self.assert_collector_metrics(fixture, countries=int(country))

    def assert_collector_metrics(self, fixture, countries):
        status, raw = request(fixture.metrics, "/metrics")
        self.assertEqual(status, 200, raw)
        raw = raw.decode()
        expected = {
            "depositar_turns_total": 1,
            "depositar_overviews_total": 1,
            "depositar_planner_queue_ms_count": 1,
            "depositar_planner_service_ms_count": 1,
            "depositar_planner_retries_total": 1,
            "depositar_turn_duration_seconds_count": 1,
            "depositar_interactions_total": 2,
            "depositar_feedback_replaced_total": 1,
            "depositar_app_events_dropped": 2,
            "depositar_country_requests_total": countries,
            "depositar_access_events_total": 8,
        }
        for name, total in expected.items():
            with self.subTest(metric=name):
                samples = metric_samples(raw, name)
                self.assertEqual(sum(samples.values()), total, samples)
                if name == "depositar_planner_retries_total":
                    (labels,) = samples
                    self.assertEqual(
                        PlannerRetry.UNREADABLE, dict(labels)["retry"]
                    )
                for labels in samples:
                    self.assertTrue(
                        dict(labels)
                        .keys()
                        .isdisjoint(
                            {
                                "client_ip",
                                "user_agent",
                                "request_id",
                                "session_id",
                            }
                        )
                    )
        access = metric_samples(raw, "depositar_access_events_total")
        self.assertEqual(
            {
                (dict(labels)["event"], dict(labels)["job"]): value
                for labels, value in access.items()
            },
            {
                (event, job): 1
                for job, events in (
                    (
                        "public-edge",
                        ("abuse_signal", "abuse_block_started", "rate_limit"),
                    ),
                    (
                        "public-entry",
                        (
                            "quota",
                            "rate_limit",
                            "challenge_failed",
                            "upstream_503",
                            "unavailable",
                        ),
                    ),
                )
                for event in events
            },
        )
        sent = metric_samples(raw, "loki_write_sent_entries_total")
        self.assertEqual(sum(sent.values()), 14, sent)
