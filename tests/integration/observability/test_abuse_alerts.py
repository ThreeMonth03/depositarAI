"""Run the shipped abuse queries against local Alloy and Loki."""

import json
import shutil
import subprocess
import tempfile
import time
import unittest
from contextlib import suppress
from http.client import HTTPConnection
from ipaddress import IPv4Address
from pathlib import Path
from random import randint
from socket import socket
from unittest.mock import patch
from urllib.parse import urlencode

import yaml

from depositarai.operations.shared.paths import repository_root
from tests.integration.public_entry.test_challenge_edge import render_plan

ROOT = repository_root()
CHART = ROOT / "deploy/charts/observability"
RULES = CHART / "files/abuse-alerts.yaml"
ALLOY = shutil.which("alloy")
LOKI = shutil.which("loki")
SECOND = 10**9
# Alloy and Loki bind their ports themselves, a moment after loopback_port()
# has chosen them. Connections of other tests start from 127.0.0.1, so they
# cannot take a port of this address in the meantime.
HOST = str(IPv4Address("127.0.0.0") + randint(2**8, 2**24 - 2))
# Alloy and Loki also open ports that the system chooses, from 32768 on.
PORTS = iter(range(20_000, 30_000))

LOKI_CONFIG = """\
auth_enabled: false
analytics: {reporting_enabled: false}
common:
  instance_addr: 127.0.0.1
  path_prefix: data
  replication_factor: 1
  ring:
    kvstore: {store: inmemory}
  storage:
    filesystem: {chunks_directory: data/chunks, rules_directory: data/rules}
schema_config:
  configs:
    - from: 2025-01-01
      store: tsdb
      object_store: filesystem
      schema: v13
      index: {prefix: index_, period: 24h}
memberlist:
  bind_addr: [127.0.0.1]
  bind_port: 0
ingester:
  lifecycler: {min_ready_duration: 0s}
"""


def loopback_port():
    """Return a free port, and each one only once."""
    while True:
        with socket() as listener, suppress(OSError):
            listener.bind((HOST, next(PORTS)))
            return listener.getsockname()[1]


def request(port, path, payload=None):
    connection = HTTPConnection(HOST, port, timeout=2)
    try:
        if payload is None:
            connection.request("GET", path)
        else:
            connection.request(
                "POST",
                path,
                json.dumps(payload),
                {"Content-Type": "application/json"},
            )
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


class AbuseAlertFixture:
    def __init__(self, case, *, collector=None, country_db=None, country=None):
        self.case = case
        root = Path(case.enterContext(tempfile.TemporaryDirectory()))
        self.processes = []
        self.loki = self.start_loki(root / "access")
        self.alloy = loopback_port()
        self.metrics = loopback_port()
        self.qa = None
        if collector is None:
            pipeline = self.alert_pipeline()
            receivers = "[loki.process.access.receiver]"
        else:
            self.qa = self.start_loki(root / "qa")
            source, pipeline = collector.split('loki.process "qa" {', 1)
            receivers = source.split("forward_to = ", 1)[1].rsplit("}", 1)[0]
            pipeline = 'loki.process "qa" {' + pipeline
            pipeline = pipeline.replace("/geoip/country.mmdb", str(country_db))
            pipeline = pipeline.replace(
                "http://fixture-obs-qa:3100", f"http://{HOST}:{self.qa}"
            )

        if country:
            self.country_port = loopback_port()
            country = country.replace("/geoip/country.mmdb", str(country_db))
            pipeline += country.replace(
                "0.0.0.0:1514", f"{HOST}:{self.country_port}"
            )

        for host in ("__OBS_NAME__", "fixture-obs"):
            pipeline = pipeline.replace(
                f"http://{host}-access:3100", f"http://{HOST}:{self.loki}"
            )
        self.start(
            root,
            "config.alloy",
            f"""
loki.source.api "fixture" {{
  http {{
    listen_address = "{HOST}"
    listen_port = {self.alloy}
  }}
  grpc {{
    listen_address = "{HOST}"
  }}
  use_incoming_timestamp = true
  forward_to = {receivers.strip()}
}}
{pipeline}
""",
            [
                ALLOY,
                "run",
                "config.alloy",
                f"--server.http.listen-addr={HOST}:{self.metrics}",
                "--storage.path=alloy",
                "--disable-reporting",
            ],
        )
        self.wait_for(lambda: request(self.alloy, "/ready")[0] == 200)
        self.group = yaml.safe_load(RULES.read_text())["groups"][0]
        self.end = time.time_ns() - 5 * SECOND

    def start_loki(self, root):
        root.mkdir()
        port = loopback_port()
        self.start(
            root,
            "loki.yaml",
            LOKI_CONFIG.replace("127.0.0.1", HOST),
            [
                LOKI,
                "-config.file=loki.yaml",
                f"-server.http-listen-address={HOST}",
                f"-server.http-listen-port={port}",
                f"-server.grpc-listen-address={HOST}",
                f"-server.grpc-listen-port={loopback_port()}",
            ],
        )
        self.wait_for(lambda: request(port, "/ready")[0] == 200)
        return port

    @staticmethod
    def alert_pipeline():
        collector = (CHART / "files/collector.alloy").read_text()
        start = collector.index('loki.process "access"')
        finish = collector.index('loki.process "quality_metrics"')
        access = collector[start:finish]
        # The alert-only fixture does not send raw traffic records.
        start = access.index("    stage.geoip {")
        finish = access.index("    stage.template {", start)
        writer = collector[collector.index('loki.write "access"') :]
        return access[:start] + access[finish:] + writer

    def start(self, root, name, config, command):
        (root / name).write_text(config)
        log = self.case.enterContext((root / f"{name}.log").open("w+"))
        process = subprocess.Popen(
            command,
            cwd=root,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        self.case.addCleanup(self.stop, process)
        self.processes.append((process, log))

    @staticmethod
    def stop(process):
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)

    def wait_for(self, ready):
        for _ in range(250):
            for child, log in self.processes:
                if child.poll() is not None:
                    log.seek(0)
                    self.case.fail(log.read())
            try:
                if ready():
                    return
            except OSError:
                pass
            time.sleep(0.1)
        for _, log in self.processes:
            log.seek(0)
        self.case.fail(
            "\n".join(log.read()[-3500:] for _, log in self.processes)
        )

    def push(self, entries, job="public-edge"):
        values = [
            [str(timestamp), json.dumps(line)]
            for timestamp, line in sorted(entries, key=lambda entry: entry[0])
        ]
        result = request(
            self.alloy,
            "/loki/api/v1/push",
            {
                "streams": [{"stream": {"job": job}, "values": values}],
            },
        )
        self.case.assertEqual(result, (204, b""))

    def rule(self, uid):
        return next(rule for rule in self.group["rules"] if rule["uid"] == uid)

    def query(self, rule, when):
        model = next(d for d in rule["data"] if d["refId"] == "A")
        port = {
            "observability-access": self.loki,
            "observability-qa": self.qa,
        }[model["datasourceUid"]]
        params = urlencode({"query": model["model"]["expr"], "time": when})
        status, raw = request(port, "/loki/api/v1/query?" + params)
        self.case.assertEqual(status, 200, raw)
        return [
            (row["metric"], int(row["value"][1]))
            for row in json.loads(raw)["data"]["result"]
        ]

    def check_repeated_query(self, event):
        block = {
            **event,
            "event": "abuse_block_started",
            "rule": "quota",
            "ttl_seconds": 600,
        }
        self.push([(self.end - SECOND, event), (self.end, block)])
        rule = self.rule("depositar-edge-block")
        expected = [({"rule": "quota"}, 1)]
        self.wait_for(lambda: self.query(rule, self.end) == expected)
        self.case.assertEqual(self.query(rule, self.end - 1), [])

    def check_shared_saturation(self, sample):
        rule = self.rule("depositar-edge-burst")
        minute = 60 * SECOND
        expected = [20, 0, 11, 12, 12, 12]
        window = [
            self.end - i * minute for i in reversed(range(len(expected)))
        ]
        entries = [
            (
                end - (i + 1) * SECOND,
                {**sample, "request_id": f"{j:02x}{i:030x}"},
            )
            for j, (end, count) in enumerate(
                zip(window, expected, strict=True)
            )
            for i in range(count)
        ]
        # A blocked response and a gateway denial do not enter the burst count.
        self.push([(window[2] - SECOND, {**sample, "blocked": "1"}), *entries])
        self.push([(window[2] - SECOND, sample)], job="public-entry")
        self.wait_for(lambda: self.query(rule, window[-1]) == [({}, 12)])
        model = next(
            d for d in rule["data"] if d["refId"] == rule["condition"]
        )
        evaluator = model["model"]["conditions"][0]["evaluator"]
        self.case.assertEqual(evaluator, {"type": "gt", "params": [11]})
        self.case.assertEqual(self.group["interval"], "1m")
        self.case.assertEqual(rule["for"], "2m")
        counts = [sum(v for _, v in self.query(rule, end)) for end in window]
        self.case.assertEqual(counts, expected)


@unittest.skipUnless(ALLOY and LOKI, "local Alloy and Loki binaries required")
class AbuseAlertTests(unittest.TestCase):
    def setUp(self):
        """Let another program take every port that the fixture chooses."""

        choose = loopback_port

        def taken_port():
            port = choose()
            other = self.enterContext(socket())
            # If this fails, the port is taken already.
            with suppress(OSError):
                other.bind(("127.0.0.1", port))
                other.listen()
            return port

        self.enterContext(patch(f"{__name__}.loopback_port", taken_port))

    def test_only_a_block_raises_the_alarm_with_raw_access_off(self):
        config = render_plan(observability_access=False)["assets"][
            "antibot-nginx.conf"
        ]
        self.assertNotIn("access_log /dev/stdout abuse_traffic", config)
        AbuseAlertFixture(self).check_repeated_query(
            {
                "event": "abuse_signal",
                "rule": "repeated_query",
                "request_id": "5" * 32,
                "subject": "a" * 32,
                "ttl_seconds": 0,
            }
        )

    def test_shared_saturation_alert_ignores_brief_bursts(self):
        # Rate and connection denials share this sampled edge log schema.
        AbuseAlertFixture(self).check_shared_saturation(
            {
                "event": "rate_limit",
                "route": "access",
                "source": "b" * 32,
                "status": 429,
                "duration_ms": 0,
                "sample_count": 33,
                "blocked": "0",
            }
        )
