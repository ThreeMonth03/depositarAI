"""Exercise the mounted product health rules and their metric inputs."""

import importlib.util
import shutil
import unittest
from base64 import b64encode
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

import yaml

from depositarai.operations.shared import kubernetes_yaml

from .chart import CHART, HELM, command, render
from .mounts import workload

PROMTOOL = shutil.which("promtool")
SPEC = importlib.util.spec_from_file_location(
    "product_health", CHART / "files/product-health.py"
)
health = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(health)
EXPIRY = "depositar_certificate_expiry_timestamp_seconds"
READY = "depositar_search_workload_ready"
EDGE = "depositar_edge_turn_responses_total"


def make_certificate(directory, name):
    key = directory / f"{name}.key"
    cert = directory / f"{name}.pem"
    result = command(
        "openssl",
        "req",
        "-x509",
        "-newkey",
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-noenc",
        "-days",
        "30",
        "-subj",
        f"/CN={name}",
        "-keyout",
        str(key),
        "-out",
        str(cert),
    )
    if result.returncode:
        raise AssertionError(result.stderr)
    return cert.read_bytes(), key.read_bytes()


class ProductHealthReaderTests(unittest.TestCase):
    def test_only_the_unreadable_source_triggers_the_alarm(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        cert, _ = make_certificate(directory, "fixture.test")
        client = Mock()
        client.get.side_effect = [
            {"data": {"leaf": b64encode(cert).decode()}},
            OSError(),
        ]
        rules = yaml.safe_load(
            (CHART / "files/product-health-alerts.yaml").read_text()
        )["groups"][0]["rules"]
        (rule,) = (
            r for r in rules if r["uid"] == "depositar-certificate-source"
        )
        self.assertEqual(rule["for"], "5m")
        metric, operator, boolean, value = rule["data"][0]["model"][
            "expr"
        ].split()
        self.assertEqual((operator, boolean), ("==", "bool"))
        failed = []
        for name in ("healthy", "missing"):
            samples = health.certificate_samples(
                "secret",
                name,
                lambda: health.secret_certificates(client, name),
            )
            if (
                f'{metric}{{source="secret",name="{name}"}} {value}\n'
                in samples
            ):
                failed.append(name)
        self.assertEqual(failed, ["missing"])

    def test_exports_all_pem_blocks_including_same_cn_and_no_key_material(
        self,
    ):
        directory = Path(self.enterContext(TemporaryDirectory()))
        first, key = make_certificate(directory, "fixture.test")
        second, _ = make_certificate(directory, "fixture.test")
        client = Mock()
        client.get.return_value = {
            "data": {
                "chain": b64encode(first + key + second).decode(),
                "leaf": b64encode(first).decode(),
                "key": b64encode(key).decode(),
            }
        }
        samples = list(health.secret_certificates(client, "fixture-tls"))
        client.get.assert_called_once_with("/api/v1", "secrets", "fixture-tls")
        self.assertEqual(len(samples), 3)
        self.assertEqual(sum('key="chain"' in s for s in samples), 2)
        self.assertEqual(len(set(samples)), 3)
        for sample in samples:
            self.assertRegex(
                sample,
                rf'^{EXPIRY}{{secret="fixture-tls",key="(?:chain|leaf)",'
                r'subject_cn="fixture.test",'
                r'fingerprint="[a-f0-9]{64}"} \d+\n$',
            )
        combined = "".join(samples)
        self.assertNotIn("PRIVATE", combined)
        self.assertNotIn(first.decode().splitlines()[1], combined)

    def test_exports_every_certificate_returned_by_the_edge(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        expected = ["edge.fixture.test", "ca.fixture.test"]
        certs = [make_certificate(directory, name)[0] for name in expected]
        target = {
            "name": "fixture-edge",
            "address": "192.0.2.10",
            "port": 443,
            "serverName": expected[0],
        }

        with (
            patch.object(health.socket, "create_connection") as connect,
            patch.object(health.ssl, "SSLContext") as context,
        ):
            tls = context.return_value.wrap_socket.return_value.__enter__
            tls.return_value.get_unverified_chain.return_value = [
                health.ssl.PEM_cert_to_DER_cert(cert.decode())
                for cert in certs
            ]
            samples = list(health.edge_certificates(target))
        connect.assert_called_once_with(("192.0.2.10", 443), 3)
        self.assertEqual(len(samples), 2)
        for sample, name in zip(samples, expected, strict=True):
            self.assertIn(f'edge="fixture-edge",subject_cn="{name}"', sample)

    def test_failed_source_has_a_down_sample_and_no_payload(self):
        client = Mock()
        client.get.side_effect = OSError("private fixture payload")
        samples = health.certificate_samples(
            "secret",
            "missing-fixture",
            lambda: health.secret_certificates(client, "missing-fixture"),
        )
        self.assertEqual(
            samples,
            'depositar_certificate_source_up{source="secret",'
            'name="missing-fixture"} 0\n',
        )

    def test_a_secret_without_certificates_is_not_a_working_source(self):
        client = Mock()
        client.get.return_value = {"data": {"key": "Zml4dHVyZQ=="}}
        samples = health.certificate_samples(
            "secret",
            "fixture-tls",
            lambda: health.secret_certificates(client, "fixture-tls"),
        )
        self.assertEqual(
            samples,
            'depositar_certificate_source_up{source="secret",'
            'name="fixture-tls"} 0\n',
        )

    def test_workload_requires_all_expected_and_observed_pods_ready(self):
        client = Mock()
        workload_name = "opensearch-search"
        for status, replicas, expected in (
            (None, 1, 0),
            ({}, 1, 0),
            ({"replicas": 1, "readyReplicas": 1}, 0, 0),
            ({"replicas": 2, "readyReplicas": 1}, 1, 0),
            ({"replicas": 1, "readyReplicas": 1}, 1, 1),
        ):
            with self.subTest(status=status, replicas=replicas):
                client.get.return_value = (
                    None
                    if status is None
                    else {"spec": {"replicas": replicas}, "status": status}
                )
                self.assertEqual(
                    health.workload_sample(
                        client, workload_name, "statefulsets"
                    ),
                    f'{READY}{{workload="{workload_name}"}} {expected}\n',
                )
        self.assertEqual(client.get.call_count, 5)
        client.get.assert_called_with(
            "/apis/apps/v1", "statefulsets", workload_name
        )

    def test_each_copy_of_the_reranker_that_exists_is_watched(self):
        def watched(ready):
            client = Mock()
            client.get.side_effect = lambda _, kind, *name: (
                {
                    "items": [
                        {
                            "metadata": {"name": copy},
                            "spec": {},
                            "status": {"readyReplicas": count},
                        }
                        for copy, count in ready.items()
                    ]
                }
                if (kind, name) == ("deployments", ())
                else None
            )
            snapshot = health.Snapshot()
            nothing = {"namespace": "", "secretNames": [], "edgeTargets": []}
            with (
                patch.object(health, "Kubernetes", return_value=client),
                patch.object(health.time, "sleep", side_effect=EOFError),
                self.assertRaises(EOFError),
            ):
                snapshot.refresh(nothing)
            return snapshot.current().decode()

        samples = watched({"reranker": 1, "reranker-2": 0, "web": 0})
        self.assertIn(f'{READY}{{workload="reranker"}} 1\n', samples)
        self.assertIn(f'{READY}{{workload="reranker-2"}} 0\n', samples)
        self.assertNotIn('workload="web"', samples)
        self.assertNotIn("reranker", watched({"web": 1}))

    def test_a_missing_deployment_list_has_no_reranker_samples(self):
        client = Mock()
        for result in (None, {}, {"items": []}):
            client.get.return_value = result
            self.assertEqual("", health.reranker_samples(client))
        client.get.side_effect = OSError
        self.assertEqual("", health.reranker_samples(client))
        client.get.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            health.reranker_samples(client)

    def test_api_readiness_follows_service_selector(self):
        api = "conversation-api"
        component = "app.kubernetes.io/component"
        slot_tag = "depositarai-catalog-slot"
        slot = "0123456789abcdef"

        def deployment(name, slot, replicas, ready, role=api):
            labels = {component: role, slot_tag: slot}
            return {
                "metadata": {"name": name},
                "spec": {
                    "replicas": replicas,
                    "template": {"metadata": {"labels": labels}},
                },
                "status": {"replicas": replicas, "readyReplicas": ready},
            }

        for routed, seed_ready, slot_ready, expected in (
            ("seed", 1, 0, 1),
            (slot, 0, 1, 1),
            (slot, 0, 0, 0),
        ):
            with self.subTest(routed=routed, slot_ready=slot_ready):
                client = Mock()
                client.get.side_effect = [
                    {"spec": {"selector": {component: api, slot_tag: routed}}},
                    {
                        "items": [
                            deployment(api, "seed", seed_ready, seed_ready),
                            deployment(f"{api}-{slot}", slot, 1, slot_ready),
                            deployment("other", slot, 1, 1, role="other"),
                        ]
                    },
                ]
                self.assertEqual(
                    health.workload_sample(client, api, "deployments"),
                    f'{READY}{{workload="{api}"}} {expected}\n',
                )
                self.assertEqual(
                    client.get.call_args_list,
                    [
                        call("/api/v1", "services", api),
                        call("/apis/apps/v1", "deployments"),
                    ],
                )

    def test_api_readiness_fails_without_one_routed_deployment(self):
        api = "conversation-api"
        component = "app.kubernetes.io/component"
        slot_tag = "depositarai-catalog-slot"
        labels = {component: api, slot_tag: "seed"}
        ready = {
            "spec": {
                "replicas": 1,
                "template": {"metadata": {"labels": labels}},
            },
            "status": {"replicas": 1, "readyReplicas": 1},
        }
        unmatched = {**labels, slot_tag: "0123456789abcdef"}
        for case, responses in (
            ("missing service", [None]),
            ("no selector", [{"spec": {}}]),
            (
                "no match",
                [{"spec": {"selector": unmatched}}, {"items": [ready]}],
            ),
            (
                "two matches",
                [{"spec": {"selector": labels}}, {"items": [ready, ready]}],
            ),
        ):
            with self.subTest(case=case):
                client = Mock()
                client.get.side_effect = responses
                self.assertEqual(
                    health.workload_sample(client, api, "deployments"),
                    f'{READY}{{workload="{api}"}} 0\n',
                )
                self.assertEqual(len(responses), client.get.call_count)


def scenario(series, checks):
    return {
        "interval": "30s",
        "input_series": [
            {"series": name, "values": values} for name, values in series
        ],
        "alert_rule_test": [
            {"eval_time": at, "alertname": rule, "exp_alerts": alerts}
            for at, rule, alerts in checks
        ],
    }


@unittest.skipUnless(HELM and PROMTOOL, "local Helm and promtool required")
class ProductHealthAlertTests(unittest.TestCase):
    def setUp(self):
        result = render(
            "--set",
            "productNamespace=fixture-product,"
            "productHealth.secretNames={fixture-tls}",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        items = list(kubernetes_yaml.objects(result.stdout))
        _, grafana = workload(items, "grafana")
        (mount,) = (
            m
            for m in grafana["volumeMounts"]
            if m.get("subPath") == "product-health-alerts.yaml"
        )
        (data,) = [
            item["data"][mount["subPath"]]
            for item in items
            if item["kind"] == "ConfigMap" and mount["subPath"] in item["data"]
        ]
        group = yaml.safe_load(data)["groups"][0]
        logs = next(
            item["data"]["log-collection-alerts.yaml"]
            for item in items
            if "log-collection-alerts.yaml" in item.get("data", {})
        )
        (log_group,) = yaml.safe_load(logs)["groups"]
        self.assertEqual(log_group["interval"], group["interval"])
        # The rule for plain results reads logs. Loki runs it in
        # tests/integration/observability.
        self.rules = {
            rule["uid"]: rule
            for rule in group["rules"] + log_group["rules"]
            if rule["uid"] != "depositar-plain-results"
        }
        self.interval = group["interval"]

    def run_fixture(self, tests):
        path = Path(self.enterContext(TemporaryDirectory()))
        rules = []
        for rule in self.rules.values():
            (query,) = rule["data"]
            self.assertEqual(rule["condition"], query["refId"])
            self.assertEqual(query["datasourceUid"], "observability-metrics")
            self.assertTrue(query["model"]["instant"])
            # Prometheus treats any returned sample as active. Grafana uses
            # the nonzero values from the mounted instant query as active.
            rules.append(
                {
                    "alert": rule["uid"],
                    "expr": f"({query['model']['expr']}) != 0",
                    "for": rule["for"],
                    "labels": rule["labels"],
                    "annotations": rule["annotations"],
                }
            )
        (path / "rules.yaml").write_text(
            yaml.safe_dump(
                {
                    "groups": [{"name": "fixture", "rules": rules}],
                }
            )
        )
        fixture = path / "fixture.yaml"
        fixture.write_text(
            yaml.safe_dump(
                {
                    "rule_files": ["rules.yaml"],
                    "evaluation_interval": self.interval,
                    "tests": tests,
                }
            )
        )
        result = command(PROMTOOL, "test", "rules", str(fixture))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def alert(self, uid, **labels):
        rule = self.rules[uid]
        annotations = dict(rule["annotations"])
        for name, value in labels.items():
            annotations["summary"] = annotations["summary"].replace(
                f"{{{{ $labels.{name} }}}}", value
            )
        return [
            {
                "exp_labels": rule["labels"] | labels,
                "exp_annotations": annotations,
            }
        ]

    def test_log_targets_missing_stopped_and_recovered(self):
        uid = "depositar-log-collection"
        alarm = self.alert(uid)
        collector = 'up{job="observability-collector"}'
        store = 'up{job="observability-storage",instance="%s"}'
        healthy = "1x24"
        stores = [(store % key, healthy) for key in ("qa", "access")]
        self.run_fixture(
            [
                scenario(
                    [(collector, healthy), *stores],
                    [("10m", uid, [])],
                ),
                scenario(
                    [(collector, healthy), stores[0]],
                    [("4m30s", uid, []), ("5m", uid, alarm)],
                ),
                scenario([], [("5m", uid, alarm)]),
                scenario(
                    [(collector, "1 0x10 1x12"), *stores],
                    [
                        ("5m", uid, []),
                        ("5m30s", uid, alarm),
                        ("6m", uid, []),
                    ],
                ),
            ]
        )

    def test_only_the_failed_source_fires_after_five_minutes(self):
        uid = "depositar-certificate-source"
        metric = "depositar_certificate_source_up"
        self.run_fixture(
            [
                scenario(
                    [
                        (
                            f'{metric}{{source="secret",name="healthy"}}',
                            "1x12",
                        ),
                        (
                            f'{metric}{{source="edge",name="missing"}}',
                            "0x10 1",
                        ),
                    ],
                    [
                        ("4m30s", uid, []),
                        (
                            "5m",
                            uid,
                            self.alert(uid, source="edge", name="missing"),
                        ),
                        ("5m30s", uid, []),
                    ],
                )
            ]
        )

    def test_certificate_warning_and_critical_at_exact_thresholds(self):
        warning = "depositar-certificate-expiry-warning"
        critical = "depositar-certificate-expiry-critical"
        labels = {
            "secret": "fixture-tls",
            "key": "ca.pem",
            "subject_cn": "ca.fixture.test",
        }
        series = ",".join(f'{k}="{v}"' for k, v in labels.items())
        day = 24 * 60 * 60
        values = [30 * day + 1, 30 * day + 30, 7 * day + 61, 7 * day + 90, 1]
        self.run_fixture(
            [
                scenario(
                    [
                        (
                            f"{EXPIRY}{{{series}}}",
                            " ".join(map(str, [*values, 40 * day])),
                        )
                    ],
                    [
                        ("0s", warning, []),
                        ("30s", warning, self.alert(warning, **labels)),
                        ("1m", critical, []),
                        ("90s", critical, self.alert(critical, **labels)),
                        ("2m", critical, self.alert(critical, **labels)),
                        ("150s", warning, []),
                        ("150s", critical, []),
                    ],
                )
            ]
        )

    def test_workload_outage_and_recovery(self):
        uid = "depositar-search-workload-unready"
        self.run_fixture(
            [
                scenario(
                    [
                        (
                            f'{READY}{{workload="{name}"}}',
                            "1 0x6 1" if name == failed else "1x8",
                        )
                        for name in health.WORKLOADS
                    ],
                    [
                        ("0s", uid, []),
                        ("2m", uid, []),
                        ("150s", uid, self.alert(uid, workload=failed)),
                        ("4m", uid, []),
                    ],
                )
                for failed in health.WORKLOADS
            ]
        )

    def test_sustained_edge_errors_fire_and_other_traffic_stays_quiet(self):
        uid = "depositar-search-edge-errors"
        self.run_fixture(
            [
                # The counter of errors begins with the first two of them.
                scenario(
                    [
                        (f'{EDGE}{{status_class="5"}}', "_ 2+2x8"),
                        (f'{EDGE}{{status_class="2"}}', "0+2x9"),
                    ],
                    [("2m", uid, []), ("150s", uid, self.alert(uid))],
                ),
                # One error alone is over before the alarm.
                scenario(
                    [(f'{EDGE}{{status_class="5"}}', "_ 1x11")],
                    [(f"{at}s", uid, []) for at in range(30, 361, 30)],
                ),
                scenario(
                    [
                        (f'{EDGE}{{status_class="5"}}', "0+12x8 96+0x10"),
                        (f'{EDGE}{{status_class="2"}}', "0+2x18"),
                    ],
                    [
                        ("0s", uid, []),
                        ("2m", uid, []),
                        ("150s", uid, self.alert(uid)),
                        ("6m", uid, []),
                    ],
                ),
                scenario(
                    [
                        (f'{EDGE}{{status_class="5"}}', "0+0x2 1+0x10"),
                        (f'{EDGE}{{status_class="2"}}', "0+10x12"),
                    ],
                    [("5m", uid, [])],
                ),
                scenario(
                    [(f'{EDGE}{{status_class="2"}}', "0+15x12")],
                    [("5m", uid, [])],
                ),
                scenario([], [("5m", uid, [])]),
            ]
        )
