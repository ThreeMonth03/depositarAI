"""The capacity script follows website sessions and reports no secrets."""

import contextlib
import io
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar
from unittest.mock import patch

from depositarai.operations import capacity

TOKEN = "secret-session-token"
COOKIE = "private-cookie-value"
ORIGIN = "https://search.example.test"


class FakeClock:
    """Shared time that moves only when a request or a pause happens."""

    def __init__(self):
        self.now, self._lock = 0.0, threading.Lock()

    def __call__(self):
        with self._lock:
            return self.now

    def advance(self, seconds):
        with self._lock:
            self.now += seconds


def reply(status, value, retry=None):
    return status, retry, json.dumps(value).encode()


def turn_reply(version, *, queue=5.0, relevant=0):
    return reply(
        200,
        {
            "version": version,
            "result": {
                "status": "ok",
                "timing_ms": {
                    "queue": queue,
                    "scope": 300.0,
                    "conversation_plan": 4000.0,
                    "search_rerank": 900.0,
                    "search_total": 2500.0,
                    "total": 7000.0,
                },
                "search": {"relevant_count": relevant},
            },
        },
    )


class FakeSite:
    """Answer the website routes; turns follow a script, then succeed."""

    def __init__(
        self, clock, turns=(), *, seconds=7.0, max_turns=20, prefix=""
    ):
        self.clock, self.turns = clock, list(turns)
        self.seconds, self.max_turns = seconds, max_turns
        self.calls, self.sessions = [], 0
        self.prefix = prefix
        self._lock = threading.Lock()

    def __call__(self, method, path, body=None, token=None):
        with self._lock:
            self.calls.append((method, path, body, token))
            if not path.startswith(self.prefix + "/api/"):
                return reply(404, {"error": {"code": "not_found"}})
            path = path.removeprefix(self.prefix)
            if (method, path) == ("POST", "/api/session"):
                self.sessions += 1
                value = {
                    "token": f"{TOKEN}-{self.sessions}",
                    "version": 0,
                    "max_turns": self.max_turns,
                }
                return reply(200, value)
            if method == "DELETE":
                return reply(200, {"status": "cleared"})
            if path == "/api/overview":
                return reply(200, {"overview": {"status": "ok"}})
            planned = self.turns.pop(0) if self.turns else None
        self.clock.advance(self.seconds)
        return planned or turn_reply(body["version"] + 1)


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.pauses = []

    def sleep(self, seconds):
        self.pauses.append(seconds)
        self.clock.advance(seconds)

    def client(self, site, **kwargs):
        return capacity.Client(
            site,
            stop_at=60,
            budget=kwargs.pop("budget", capacity.Budget(20)),
            clock=self.clock,
            sleep=self.sleep,
            **kwargs,
        )

    def test_follows_versions_retry_hints_and_session_rotation(self):
        busy = reply(429, {"error": {"code": "busy"}}, "3")
        changed = reply(409, {"error": {"code": "session_changed"}})
        site = FakeSite(
            self.clock,
            [turn_reply(1), busy, turn_reply(2), changed],
            max_turns=2,
        )
        client = self.client(site)
        client.run()
        turns = [call for call in site.calls if call[1] == "/api/turn"]
        self.assertEqual(
            [0, 1, 1, 0], [call[2]["version"] for call in turns[:4]]
        )
        self.assertEqual(3, self.pauses[0])
        # The turn limit and the conflict each closed the session.
        deletes = [call for call in site.calls if call[0] == "DELETE"]
        self.assertEqual(
            [f"{TOKEN}-{n}" for n in range(1, len(deletes) + 1)],
            [call[3] for call in deletes],
        )
        self.assertGreaterEqual(site.sessions, 3)
        self.assertIsNone(client.token)
        statuses = [sample.status for sample in client.samples]
        self.assertEqual([200, 429, 200, 409], statuses[:4])

    def test_lost_session_never_reuses_its_version_or_requests_a_summary(
        self,
    ):
        for lost in (
            reply(410, {"error": {"code": "session_expired"}}),
            reply(200, {"result": {"search": {"relevant_count": 1}}}),
        ):
            with self.subTest(status=lost[0]):
                site = FakeSite(self.clock, [turn_reply(1), lost])
                client = self.client(site, overview=True)
                client.stop_at = self.clock() + 20
                client.run()
                turns = [
                    (token, body["version"])
                    for _, path, body, token in site.calls
                    if path == "/api/turn"
                ]
                self.assertEqual(
                    [(f"{TOKEN}-1", 0), (f"{TOKEN}-1", 1), (f"{TOKEN}-2", 0)],
                    turns,
                )
                paths = [call[1] for call in site.calls]
                self.assertNotIn("/api/overview", paths)

    def test_flood_client_ignores_retry_hints_but_still_pauses(self):
        busy = reply(429, {"error": {"code": "busy"}}, "9")
        site = FakeSite(self.clock, [busy, busy], seconds=0.5)
        self.client(site, patient=False).run()
        self.assertEqual([capacity.FLOOD_PAUSE_SECONDS] * 2, self.pauses[:2])

    def test_retry_hints_are_bounded(self):
        for header, expected in (
            ("3", 3),
            ("0", 1),
            ("120", capacity.MAX_RETRY_SECONDS),
            ("-1", 2),
            ("soon", 2),
            (None, 2),
        ):
            with self.subTest(header=header):
                self.assertEqual(expected, capacity._retry_seconds(header))

    def test_expired_window_only_allows_session_cleanup(self):
        for slow in ("/api/session", "/api/turn"):
            with self.subTest(slow=slow):
                site = FakeSite(self.clock, [turn_reply(1, relevant=1)])

                def delayed(method, path, body=None, token=None):
                    if path == slow:
                        self.clock.advance(12)
                    return site(method, path, body, token)

                client = self.client(delayed, overview=True)
                client.stop_at = int(self.clock()) + 10
                client.run()
                expected = [("POST", "/api/session")]
                if slow == "/api/turn":
                    expected.append(("POST", "/api/turn"))
                expected.append(("DELETE", "/api/session"))
                self.assertEqual(expected, [row[:2] for row in site.calls])

    def test_overview_follows_relevant_results_only(self):
        site = FakeSite(self.clock, [turn_reply(1, relevant=2), turn_reply(2)])
        client = self.client(site, overview=True)
        client.stop_at = 10
        client.run()
        self.assertEqual(
            ["turn", "overview", "turn"],
            [sample.kind for sample in client.samples],
        )

    def test_turn_and_overview_outcomes_are_both_read(self):
        for value, code in (
            ({"version": 1, "result": {"status": "ok"}}, "ok"),
            ({"overview": {"status": "ok", "sentences": []}}, "ok"),
            ({"overview": {"status": "none", "sentences": []}}, "none"),
            ({"version": 1}, "invalid_response"),
        ):
            with self.subTest(value=value):
                kind = "overview" if "overview" in value else "turn"
                self.assertEqual(code, capacity._code(200, value, kind))

    def test_bad_turns_use_the_budget_without_counting_as_completed(self):
        for bad in (
            (200, None, b"<html>"),
            reply(200, {"version": 1}),
            reply(200, {"version": 1, "overview": {"status": "ok"}}),
            reply(200, {"version": 1, "result": {"status": "unknown"}}),
            reply(200, {"result": {"status": "ok"}}),
        ):
            with self.subTest(bad=bad):
                budget = capacity.Budget(1)
                site = FakeSite(self.clock, [bad])
                client = self.client(site, budget=budget)
                client.run()
                self.assertTrue(budget.halt.is_set())
                summary = capacity.summarize(client.samples, 60)
                self.assertEqual(0, summary["completed"])
                self.assertEqual(
                    {"200 invalid_response": 1}, summary["outcomes"]
                )

    def test_overview_failures_share_the_turn_budget(self):
        for bad in (
            reply(503, {"error": {"code": "upstream_unavailable"}}),
            (200, None, b"<html>"),
            reply(200, {"result": {"status": "ok"}}),
        ):
            with self.subTest(bad=bad):
                site = FakeSite(self.clock, [turn_reply(1, relevant=1)])

                def answer(method, path, body=None, token=None):
                    if path == "/api/overview":
                        return bad
                    return site(method, path, body, token)

                budget = capacity.Budget(1)
                client = self.client(answer, budget=budget, overview=True)
                client.run()
                self.assertTrue(budget.halt.is_set())
                self.assertEqual(1, budget.failures)
                self.assertEqual(
                    ["turn", "overview"],
                    [sample.kind for sample in client.samples],
                )

    def test_refusals_and_busy_replies_keep_their_categories(self):
        turns = [
            reply(200, {"version": 0, "result": {"status": "rejected"}}),
            reply(429, {"error": {"code": "busy"}}),
        ]
        client = self.client(FakeSite(self.clock, turns))
        client.stop_at = 15
        client.run()
        summary = capacity.summarize(client.samples, 15)
        self.assertEqual(0, client.budget.failures)
        self.assertEqual(
            {"200 rejected": 1, "429 busy": 1}, summary["outcomes"]
        )

    def test_unexpected_failures_stop_every_client(self):
        budget = capacity.Budget(2)
        failing = reply(503, {"error": {"code": "upstream_unavailable"}})
        site = FakeSite(self.clock, [failing] * 10)
        first = self.client(site, budget=budget)
        second = self.client(site, budget=budget)
        first.run()
        second.run()
        self.assertTrue(budget.halt.is_set())
        self.assertEqual(2, len(first.samples))
        self.assertEqual([], second.samples)

    def test_connection_errors_are_counted_not_raised(self):
        def broken(*_args):
            self.clock.advance(1)
            raise ConnectionResetError("private detail")

        budget = capacity.Budget(3)
        client = self.client(broken, budget=budget)
        client.run()
        self.assertTrue(budget.halt.is_set())


def sample(seconds, status=200, code="ok", **stages):
    return capacity.Sample("turn", 0.0, seconds, status, code, stages)


class SummaryTests(unittest.TestCase):
    def test_rates_percentiles_ratios_and_slowest_component(self):
        samples = [
            sample(n, queue=1000.0 * n, scope=300.0, search_rerank=900.0)
            for n in range(1, 11)
        ]
        samples += [sample(0.1, 429, "busy"), sample(0.1, 429, "busy")]
        # Plain searches when the line was full are not completed turns.
        samples += [sample(2.0, 200, "degraded", search_retrieve=40.0)] * 4
        summary = capacity.summarize(samples, 120)
        self.assertEqual(16, summary["turn_attempts"])
        self.assertEqual(10, summary["completed"])
        self.assertEqual(5.0, summary["non_degraded_replies_per_minute"])
        self.assertEqual(
            {"p50": 5, "p95": 10, "max": 10}, summary["latency_seconds"]
        )
        self.assertEqual(2, summary["rejected_429"])
        self.assertEqual(0.125, summary["rejected_429_ratio"])
        self.assertEqual(4, summary["degraded"])
        self.assertEqual(0.25, summary["degraded_ratio"])
        self.assertEqual(
            {"p50": 2.0, "p95": 2.0, "max": 2.0},
            summary["degraded_latency_seconds"],
        )
        self.assertEqual(
            {"200 degraded": 4, "200 ok": 10, "429 busy": 2},
            summary["outcomes"],
        )
        self.assertNotIn("search_retrieve", summary["server_stage_median_ms"])
        self.assertEqual(5500.0, summary["server_stage_median_ms"]["queue"])
        self.assertEqual("search_rerank", summary["slowest_stage"])

    def test_empty_run_has_no_latency(self):
        summary = capacity.summarize([], 60)
        self.assertEqual(0, summary["non_degraded_replies_per_minute"])
        self.assertIsNone(summary["latency_seconds"]["p50"])
        self.assertIsNone(summary["slowest_stage"])

    def test_untrusted_codes_and_stage_names_are_not_reported(self):
        value = {
            "error": {"code": "Token " + TOKEN},
            "result": {"timing_ms": {"x" * 41: 1, "nan": float("nan")}},
        }
        self.assertEqual("other", capacity._code(503, value, "turn"))
        self.assertEqual({}, capacity._stages(value, private_diagnostics=True))


class MeasureTests(unittest.TestCase):
    def options(self, **overrides):
        options = vars(
            capacity.parse_arguments(
                ["--origin", ORIGIN, "--duration", "30", "--levels", "1,2"]
            )
        )
        options.update(overrides)
        return options

    def test_report_runs_levels_and_flood_without_secrets(self):
        clock = FakeClock()
        site = FakeSite(clock)
        report = capacity.measure(
            site, self.options(), clock=clock, sleep=clock.advance
        )
        self.assertEqual({"1", "2"}, set(report["levels"]))
        self.assertEqual({"flood", "probe"}, set(report["flood"]))
        self.assertGreater(report["levels"]["2"]["completed"], 0)
        self.assertFalse(report["stopped_by_error_limit"])
        text = json.dumps(report)
        for secret in (TOKEN, ORIGIN, "search.example", *capacity.QUERIES):
            self.assertNotIn(secret, text)
        opened = sum(
            call[1] == "/api/session" and call[0] == "POST"
            for call in site.calls
        )
        closed = sum(call[0] == "DELETE" for call in site.calls)
        self.assertEqual(opened, closed)
        self.assertEqual("not_measured", report["stage_timing"])
        self.assertEqual(
            {"total": 7000.0}, report["levels"]["1"]["server_stage_median_ms"]
        )
        self.assertIsNone(report["flood"]["probe"]["slowest_stage"])

    def test_private_mode_uses_operator_routes_and_reports_components(self):
        clock = FakeClock()
        prefix = "/_depositar_operator"
        site = FakeSite(clock, [turn_reply(1, relevant=2)], prefix=prefix)
        options = vars(
            capacity.parse_arguments(
                [
                    "--origin",
                    ORIGIN,
                    "--private-diagnostics",
                    "--overview",
                    "--levels",
                    "1",
                    "--duration",
                    "30",
                ]
            )
        )
        report = capacity.measure(
            site, options, clock=clock, sleep=clock.advance
        )
        self.assertFalse(report["stopped_by_error_limit"])
        self.assertEqual("private_diagnostics", report["stage_timing"])
        self.assertEqual(
            {
                prefix + "/api/" + name
                for name in ("session", "turn", "overview")
            },
            {call[1] for call in site.calls},
        )
        stages = report["levels"]["1"]["server_stage_median_ms"]
        self.assertEqual(5.0, stages["queue"])
        self.assertEqual(900.0, stages["search_rerank"])
        self.assertEqual(
            "conversation_plan", report["levels"]["1"]["slowest_stage"]
        )

    def test_arguments_are_bounded(self):
        for argv in (
            ["--levels", "1,17"],
            ["--levels", "1,2,3,4,5,6,7"],
            ["--levels", "0"],
            ["--duration", "601"],
            ["--duration", "5"],
            ["--think", "-1"],
            ["--max-errors", "0"],
        ):
            with (
                self.subTest(argv=argv),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                capacity.parse_arguments(["--origin", ORIGIN, *argv])
        for origin in (
            "https://user:pass@search.example.test",
            "https://search.example.test/path",
            "ftp://search.example.test",
            "https://search.example.test?x=1",
        ):
            with (
                self.subTest(origin=origin),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                capacity.parse_arguments(["--origin", origin])

    def test_cookie_comes_from_the_environment_and_is_not_printed(self):
        seen = {}

        def fake_measure(site, options):
            seen["cookie"] = site.cookie
            return {"stopped_by_error_limit": False}

        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.dict("os.environ", {"SEARCH_LOAD_COOKIE": COOKIE}),
            patch.object(capacity, "measure", fake_measure),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            self.assertEqual(0, capacity.main(["--origin", ORIGIN]))
        estimate = 5 * (
            60 + 2 * capacity.REQUEST_SECONDS + capacity.SETTLE_SECONDS
        )
        self.assertIn(f"estimated {estimate} s", stderr.getvalue())
        self.assertEqual(COOKIE, seen["cookie"])
        self.assertNotIn(COOKIE, stdout.getvalue() + stderr.getvalue())
        self.assertNotIn(ORIGIN, stdout.getvalue() + stderr.getvalue())


class LocalHandler(BaseHTTPRequestHandler):
    seen: ClassVar[list[tuple[str, dict[str, str], bytes]]] = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        self.seen.append(
            (
                self.path,
                {name.lower(): value for name, value in self.headers.items()},
                self.rfile.read(length),
            )
        )
        if self.path == "/api/turn":
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:9/elsewhere")
            self.end_headers()
            return
        body = b'{"error":{"code":"busy"}}'
        self.send_response(429)
        self.send_header("Retry-After", "4")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class SiteTests(unittest.TestCase):
    def test_local_http_headers_errors_and_no_redirects(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), LocalHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        site = capacity.Site(origin, cookie=COOKIE)
        LocalHandler.seen.clear()
        status, retry, raw = site("POST", "/api/session", {}, TOKEN)
        self.assertEqual((429, "4"), (status, retry))
        self.assertEqual("busy", json.loads(raw)["error"]["code"])
        path, headers, body = LocalHandler.seen[0]
        self.assertEqual("/api/session", path)
        self.assertEqual(origin, headers["origin"])
        self.assertEqual("Bearer " + TOKEN, headers["authorization"])
        self.assertEqual(COOKIE, headers["cookie"])
        self.assertEqual("application/json", headers["content-type"])
        self.assertEqual(b"{}", body)
        status, _, _ = site("POST", "/api/turn", {"version": 0})
        self.assertEqual(302, status)
        self.assertEqual(2, len(LocalHandler.seen))


if __name__ == "__main__":
    unittest.main()
