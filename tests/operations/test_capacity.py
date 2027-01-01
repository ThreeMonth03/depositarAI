"""The capacity script follows website sessions and reports no secrets."""

import contextlib
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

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
        if path == "/trace-policy.json":
            return reply(200, {"available": False})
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
                return reply(
                    200,
                    {
                        "version": body["version"],
                        "overview": {
                            "status": "ok",
                            "sentences": [{"text": "data", "sources": [1]}],
                        },
                    },
                )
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

    def test_flood_pauses_between_successful_turns(self):
        client = self.client(FakeSite(self.clock, seconds=0.5), patient=False)
        client.stop_at = 1
        client.run()
        self.assertEqual(2, len(client.samples))
        self.assertEqual([capacity.FLOOD_PAUSE_SECONDS], self.pauses)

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
                    summary = capacity.summarize(client.samples, 10)
                    self.assertEqual({"0 cut": 1}, summary["overviews"])
                    self.assertEqual(0, summary["summary_seconds"]["count"])
                    self.assertEqual(0, client.budget.failures)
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
        # A site can write its summaries only on request.
        [body] = [call[2] for call in site.calls if "overview" in call[1]]
        self.assertIs(True, body["manual"])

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

    def test_interrupt_stops_and_joins_both_workers(self):
        budget = capacity.Budget(20)
        site = FakeSite(self.clock)
        clients = [self.client(site, budget=budget) for _ in range(2)]
        first, second = Mock(), Mock()
        first.join.side_effect = [KeyboardInterrupt, None]
        second.join.side_effect = clients[1].run
        with patch.object(threading, "Thread", side_effect=[first, second]):
            with self.assertRaises(KeyboardInterrupt):
                capacity.run_clients(clients, budget)
        self.assertTrue(budget.halt.is_set())
        self.assertEqual(2, first.join.call_count)
        second.join.assert_called_once_with()
        self.assertEqual(0, site.sessions)

    def test_worker_fault_stops_other_clients(self):
        site = FakeSite(self.clock)

        def broken(method, path, body, token):
            if path == "/api/turn":
                raise RuntimeError
            return site(method, path, body, token)

        first = self.client(broken)
        with self.assertRaises(RuntimeError):
            first.run()
        self.client(site, budget=first.budget).run()
        self.assertEqual(1, site.sessions)
        self.assertEqual("DELETE", site.calls[-1][0])

    def test_busy_delete_retries_the_same_session(self):
        site = FakeSite(self.clock, seconds=60)

        def answer(method, path, body, token):
            result = site(method, path, body, token)
            if method == "DELETE":
                return reply(429, {"error": {"code": "session_busy"}})
            return result

        client = self.client(answer, budget=capacity.Budget(1))
        client.run()
        delete = ("DELETE", "/api/session", None, f"{TOKEN}-1")
        self.assertEqual([delete, delete], site.calls[-2:])
        self.assertTrue(client.budget.halt.is_set())

    def test_connection_errors_are_counted_not_raised(self):
        def broken(*_args):
            self.clock.advance(1)
            raise ConnectionResetError("private detail")

        budget = capacity.Budget(3)
        client = self.client(broken, budget=budget)
        client.run()
        self.assertTrue(budget.halt.is_set())


class MeasureTests(unittest.TestCase):
    def options(self, **overrides):
        options = vars(
            capacity.parse_arguments(
                ["--origin", ORIGIN, "--duration", "30", "--levels", "1,2"]
            )
        )
        options.update(overrides)
        return options

    def arrivals(self, schedule, *flags):
        return vars(
            capacity.parse_arguments(
                [
                    "--origin",
                    ORIGIN,
                    "--duration",
                    "12",
                    "--arrivals",
                    schedule,
                    *flags,
                ]
            )
        )

    def test_steady_arrivals_queue_behind_a_single_server(self):
        # Each worker advances its own virtual time. The server holds
        # replies until all three requests are in its line.
        local = threading.local()
        line = threading.Barrier(3)
        starts = []

        def clock():
            if not hasattr(local, "clock"):
                local.clock = FakeClock()
            return local.clock()

        def sleep(seconds):
            local.clock.advance(seconds)

        site = FakeSite(FakeClock(), seconds=0)

        def serial(method, path, body=None, token=None):
            if path == "/api/turn":
                starts.append(clock())
                line.wait()
                free = 0
                for start in sorted(starts):
                    free = max(free, start) + 5
                    if start == clock():
                        break
                sleep(free - clock())
            return site(method, path, body, token)

        report = capacity.measure(
            serial, self.arrivals("1,2"), clock=clock, sleep=sleep
        )
        self.assertEqual([0, 4, 8], sorted(starts))
        rows = report["arrivals"]
        self.assertEqual([0, 4, 8], [r["planned_seconds"] for r in rows])
        self.assertEqual([5, 6, 7], [r["list_seconds"] for r in rows])
        self.assertEqual([None] * 3, [r["summary_seconds"] for r in rows])
        self.assertEqual(3, site.sessions)
        turns = [c for c in site.calls if c[1] == "/api/turn"]
        self.assertEqual(3, len({c[3] for c in turns}))
        self.assertCountEqual(
            capacity.ARRIVAL_QUERIES[:3], [c[2]["query"] for c in turns]
        )
        self.assertEqual(3, sum(c[0] == "DELETE" for c in site.calls))
        self.assertEqual({"median": 6, "max": 7}, report["list_seconds"])
        self.assertEqual(
            {"median": 6, "max": 7}, report["reply_seconds_by_outcome"]["full"]
        )
        self.assertEqual(3, report["outcomes"]["full"])
        self.assertEqual("arrivals", report["parameters"]["scenario"])
        self.assertNotIn("flood", report)
        self.assertNotIn("levels", report)

    def test_burst_counts_late_starts_and_summary_from_the_plan(self):
        clock = FakeClock()
        site = FakeSite(
            clock,
            [turn_reply(1, relevant=1)],
            seconds=2,
            prefix=capacity.OPERATOR_PREFIX,
        )

        def delayed(method, path, body=None, token=None):
            if method == "POST" and path.endswith("/api/session"):
                clock.advance(1)
            if path.endswith("/api/overview"):
                clock.advance(3)
            return site(method, path, body, token)

        def start_late(clients, budget):
            clock.advance(2)
            return run_clients(clients, budget)

        run_clients = capacity.run_clients
        with patch.object(capacity, "run_clients", start_late):
            report = capacity.measure(
                delayed,
                self.arrivals("1,0", "--overview", "--private-diagnostics"),
                clock=clock,
                sleep=clock.advance,
            )
        row = report["arrivals"][0]
        self.assertEqual(0, row["planned_seconds"])
        self.assertEqual(2, row["start_lag_seconds"])
        self.assertEqual(5, row["list_seconds"])
        self.assertEqual(8, row["summary_seconds"])
        self.assertEqual(5, row["server_stage_ms"]["queue"])
        self.assertEqual({"median": 8, "max": 8}, report["summary_seconds"])

    def test_arrivals_keep_the_list_when_a_summary_is_missing(self):
        for status, value, stopped in (
            (200, {"overview": {"status": "none"}}, False),
            (429, {"error": {"code": "busy"}}, False),
            (503, {}, True),
        ):
            with self.subTest(status=status):
                clock = FakeClock()
                site = FakeSite(clock, [turn_reply(1, relevant=1)])

                def answer(method, path, body=None, token=None):
                    if path == "/api/overview":
                        return reply(status, value)
                    return site(method, path, body, token)

                report = capacity.measure(
                    answer,
                    self.arrivals("1,0", "--overview", "--max-errors", "1"),
                    clock=clock,
                    sleep=clock.advance,
                )
                row = report["arrivals"][0]
                self.assertEqual("full", row["outcome"])
                self.assertEqual(7, row["list_seconds"])
                self.assertIsNone(row["summary_seconds"])
                self.assertEqual(stopped, report["stopped_by_error_limit"])
                self.assertEqual("DELETE", site.calls[-1][0])

    def test_arrival_deadline_only_allows_cleanup_after_expiry(self):
        for slow in ("/api/session", "/api/turn"):
            with self.subTest(slow=slow):
                clock = FakeClock()
                site = FakeSite(clock, [turn_reply(1, relevant=1)])

                def delayed(method, path, body=None, token=None):
                    if path == slow:
                        clock.advance(12)
                    return site(method, path, body, token)

                report = capacity.measure(
                    delayed,
                    self.arrivals("0,1", "--overview"),
                    clock=clock,
                    sleep=clock.advance,
                )
                row = report["arrivals"][0]
                self.assertEqual(6, row["planned_seconds"])
                self.assertEqual("DELETE", site.calls[-1][0])
                self.assertIsNone(row["summary_seconds"])
                if slow == "/api/session":
                    self.assertEqual("skipped", row["outcome"])
                    self.assertEqual(2, len(site.calls))
                else:
                    self.assertEqual(19, row["list_seconds"])
                    self.assertEqual("0 cut", row["summary_outcome"])
                    self.assertEqual(3, len(site.calls))

    def test_arrivals_enforce_bounds_before_allocating_workers(self):
        options = self.arrivals("1,0")
        for changes in (
            {"arrivals": (capacity.MAX_CLIENTS, 1)},
            {"arrivals": (-1, 2)},
            {"duration": capacity.MAX_DURATION_SECONDS + 1},
        ):
            with (
                self.subTest(changes=changes),
                patch.object(capacity, "run_clients") as run,
            ):
                with self.assertRaises(ValueError):
                    capacity.measure(FakeSite(FakeClock()), options | changes)
                run.assert_not_called()

    def test_each_burst_reply_counts_once_without_disclosing_input(self):
        clock = FakeClock()
        turns = [
            turn_reply(1, relevant=1),
            reply(
                200,
                {
                    "version": 1,
                    "result": {"status": "degraded", "search": {"cards": []}},
                },
            ),
            reply(429, {"error": {"code": "busy"}}, "9"),
            reply(429, {"error": {"code": "quota_exceeded"}}),
            reply(200, {"version": 0, "result": {"status": "rejected"}}),
            reply(
                200,
                {"version": 0, "result": {"status": "clarification_required"}},
            ),
        ]
        site = FakeSite(clock, turns, seconds=1)
        report = capacity.measure(
            site,
            self.arrivals("6,0", "--no-overview"),
            clock=clock,
            sleep=clock.advance,
        )
        rows = report["arrivals"]
        self.assertEqual([0] * 6, [r["planned_seconds"] for r in rows])
        self.assertEqual(
            {"full": 1, "plain": 1, "busy": 1, "refusal": 3},
            report["outcomes"],
        )
        self.assertEqual(2, sum(r["list_seconds"] is not None for r in rows))
        self.assertTrue(all("summary_seconds" not in r for r in rows))
        self.assertNotIn("summary_seconds", report)
        self.assertEqual(6, site.sessions)
        self.assertEqual(6, sum(c[1] == "/api/turn" for c in site.calls))
        self.assertEqual(6, sum(c[0] == "DELETE" for c in site.calls))
        self.assertFalse(report["stopped_by_error_limit"])
        for secret in (TOKEN, ORIGIN, *capacity.ARRIVAL_QUERIES):
            self.assertNotIn(secret, json.dumps(report))

    def test_arrivals_stop_on_errors_and_keep_unstarted_visitors(self):
        clock = FakeClock()
        site = FakeSite(clock, [reply(503, {})])

        def run_in_order(clients, budget):
            for client in clients:
                client.run()
            return not budget.halt.is_set()

        with patch.object(capacity, "run_clients", run_in_order):
            report = capacity.measure(
                site,
                self.arrivals("1,2", "--max-errors", "1"),
                clock=clock,
                sleep=clock.advance,
            )
        self.assertTrue(report["stopped_by_error_limit"])
        self.assertEqual({"error": 1, "skipped": 2}, report["outcomes"])
        self.assertEqual(1, site.sessions)
        self.assertEqual("DELETE", site.calls[-1][0])

    def test_arrivals_count_a_failed_session_before_any_turn(self):
        clock = FakeClock()

        def refuse(_method, path, *_args):
            if path == "/trace-policy.json":
                return reply(200, {"available": False})
            clock.advance(2)
            return reply(429, {"error": {"code": "session_capacity"}})

        report = capacity.measure(
            refuse,
            self.arrivals("1,0", "--max-errors", "1"),
            clock=clock,
            sleep=clock.advance,
        )
        self.assertTrue(report["stopped_by_error_limit"])
        self.assertEqual({"busy": 1}, report["outcomes"])
        row = report["arrivals"][0]
        self.assertEqual(2, row["reply_seconds"])
        self.assertIsNone(row["list_seconds"])

    def test_arrivals_use_one_window_and_report_an_error_stop(self):
        stderr = io.StringIO()
        with (
            patch.object(capacity, "Site"),
            patch.object(
                capacity,
                "measure",
                return_value={"stopped_by_error_limit": True},
            ),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(stderr),
        ):
            status = capacity.main(["--origin", ORIGIN, "--arrivals", "2,3"])
        self.assertEqual(1, status)
        estimate = 60 + 2 * capacity.REQUEST_SECONDS + capacity.SETTLE_SECONDS
        self.assertIn(f"estimated {estimate} s", stderr.getvalue())

    def test_arrivals_refuse_oversized_or_ambiguous_schedules(self):
        for duration in ("0", str(capacity.MAX_DURATION_SECONDS + 1)):
            with (
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                self.arrivals("1,1", "--duration", duration)
        for schedule in (
            "0,0",
            "-1,1",
            "1,-1",
            "1.5,2",
            "1",
            "1,2,3",
            f"{capacity.MAX_CLIENTS},1",
            f"0,{capacity.MAX_CLIENTS + 1}",
        ):
            with (
                self.subTest(schedule=schedule),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                self.arrivals(schedule)
        for flag in ("--scenario", "--levels", "--think"):
            with (
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                self.arrivals(
                    "1,1", flag, "1" if flag != "--scenario" else "all"
                )

    def visitor_run(self, search, overview):
        local = threading.local()
        site = FakeSite(FakeClock(), seconds=0)
        start = FakeClock()

        def clock():
            return getattr(local, "now", start())

        def advance(seconds):
            local.now = clock() + seconds

        def answer(method, path, body=None, token=None):
            if path == "/api/turn":
                advance(search)
                index = capacity.QUERIES.index(body["query"])
                if index == 2:
                    advance(15 - search)
                    return reply(429, {"error": {"code": "busy"}})
                if index == 3:
                    advance(15 - search)
                    return reply(
                        200,
                        {
                            "version": 1,
                            "result": {
                                "status": "degraded",
                                "message": {"code": "plan_unavailable"},
                                "search": {"cards": [{}]},
                            },
                        },
                    )
                local.index = index
                return turn_reply(1, relevant=1)
            if path == "/api/overview":
                advance(overview)
                if local.index:
                    site(method, path, body, token)
                    return reply(503, {"error": {"code": "unavailable"}})
            return site(method, path, body, token)

        options = self.options(
            scenario="levels", levels=[1, 2, 4], duration=15
        )
        report = capacity.measure(
            answer, options, clock=clock, sleep=start.advance
        )
        self.assertEqual(7, site.sessions)
        self.assertEqual(7, sum(c[0] == "DELETE" for c in site.calls))
        self.assertEqual(5, sum(c[1] == "/api/overview" for c in site.calls))
        self.assertNotIn(TOKEN, json.dumps(report))
        for level, lists in (("1", 1), ("2", 2), ("4", 3)):
            row = report["levels"][level]
            self.assertEqual(lists, row["list_seconds"]["count"])
            self.assertEqual(search, row["list_seconds"]["median"])
            self.assertEqual(1, row["summary_seconds"]["count"])
            self.assertEqual(search + overview, row["summary_seconds"]["p95"])
        self.assertEqual(15, row["list_seconds"]["p95"])
        self.assertEqual(1, row["outcomes"]["429 busy"])
        self.assertEqual(1, row["outcomes"]["200 degraded plan_unavailable"])
        self.assertEqual(1, row["overviews"]["503 unavailable"])
        return report

    def test_a_slower_summary_shows_beside_a_faster_list(self):
        before, raised = self.visitor_run(12, 3), self.visitor_run(9, 8)
        for level in ("1", "2", "4"):
            rows = [run["levels"][level] for run in (before, raised)]
            lists = [row["list_seconds"]["median"] for row in rows]
            summaries = [row["summary_seconds"]["median"] for row in rows]
            self.assertEqual(([12, 9], [15, 17]), (lists, summaries))

    def test_empty_or_wrong_version_summary_is_not_a_success(self):
        for version, sentences in ((1, []), (2, [{"text": "data"}])):
            clock = FakeClock()
            site = FakeSite(clock, [turn_reply(1, relevant=1)])

            def answer(method, path, body=None, token=None):
                if path == "/api/overview":
                    return reply(
                        200,
                        {
                            "version": version,
                            "overview": {
                                "status": "ok",
                                "sentences": sentences,
                            },
                        },
                    )
                return site(method, path, body, token)

            report = capacity.measure(
                answer,
                self.options(scenario="levels", levels=[1], max_errors=1),
                clock=clock,
                sleep=clock.advance,
            )
            self.assertTrue(report["stopped_by_error_limit"])
            row = report["levels"]["1"]
            self.assertEqual(1, row["list_seconds"]["count"])
            self.assertEqual(0, row["summary_seconds"]["count"])
            self.assertEqual({"200 invalid_response": 1}, row["overviews"])

    def test_filters_without_confirmation_have_no_summary_offer(self):
        clock = FakeClock()
        value = json.loads(turn_reply(1, relevant=1)[2])
        value["result"]["search"]["warnings"] = [
            "condition_filter_unavailable"
        ]
        site = FakeSite(clock, [reply(200, value)])
        report = capacity.measure(
            site,
            self.options(scenario="levels", levels=[1], duration=10),
            clock=clock,
            sleep=clock.advance,
        )
        row = report["levels"]["1"]
        self.assertEqual(2, row["list_seconds"]["count"])
        self.assertEqual(0, row["summary_seconds"]["count"])
        self.assertEqual({}, row["overviews"])

    def test_error_stop_shortens_the_rate_window(self):
        clock = FakeClock()
        site = FakeSite(clock, [turn_reply(1), reply(503, {})], seconds=5)
        report = capacity.measure(
            site, self.options(max_errors=1), clock=clock, sleep=clock.advance
        )
        row = report["levels"]["1"]
        self.assertEqual(10, row["window_seconds"])
        self.assertEqual(6, row["non_degraded_replies_per_minute"])
        self.assertTrue(report["stopped_by_error_limit"])
        self.assertNotIn("flood", report)

    def test_existing_report_stops_before_the_policy_request(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(capacity, "Site") as site,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            path = Path(folder) / "report"
            path.write_text("keep")
            status = capacity.main(["--origin", ORIGIN, "--output", str(path)])
            self.assertEqual(1, status)
            site.return_value.assert_not_called()
            self.assertEqual("keep", path.read_text())

    def test_unreadable_policy_stops_before_opening_a_session(self):
        with patch.object(capacity, "Site") as site:
            site.return_value.return_value = reply(503, {"error": TOKEN})
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                self.assertEqual(1, capacity.main(["--origin", ORIGIN]))
            site.return_value.assert_called_once_with(
                "GET", "/trace-policy.json", None, None
            )
            self.assertNotIn(TOKEN, stderr.getvalue())

    def test_site_without_summary_omits_its_columns(self):
        clock = FakeClock()
        site = FakeSite(clock, [turn_reply(1, relevant=1)])

        def answer(method, path, body=None, token=None):
            if path == "/trace-policy.json":
                return reply(
                    200,
                    {"available": False, "features": {"ai_summary": False}},
                )
            return site(method, path, body, token)

        report = capacity.measure(
            answer,
            self.options(scenario="levels", levels=[1]),
            clock=clock,
            sleep=clock.advance,
        )
        self.assertFalse(report["ai_summary"])
        row = report["levels"]["1"]
        self.assertNotIn("summary_seconds", row)
        self.assertNotIn("overviews", row)
        self.assertNotIn("/api/overview", [call[1] for call in site.calls])

    def test_default_level_keeps_the_original_numbers(self):
        clock = FakeClock()
        report = capacity.measure(
            FakeSite(clock),
            self.options(scenario="levels", levels=[1]),
            clock=clock,
            sleep=clock.advance,
        )
        level = report["levels"]["1"]
        self.assertEqual(5, level["completed"])
        self.assertEqual(8.57, level["non_degraded_replies_per_minute"])
        self.assertEqual(
            {"p50": 7, "p95": 7, "max": 7}, level["latency_seconds"]
        )
        self.assertEqual({"200 ok": 5}, level["outcomes"])
        self.assertNotIn("arrivals", report)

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
