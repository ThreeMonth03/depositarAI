"""Measure website search capacity with a few bounded, concurrent clients.

Run it only against a test site you may load, inside an agreed window.
By default each client opens a session and searches repeatedly. A busy
client waits its Retry-After, except in the flood. With --arrivals each
visitor asks once and the clock starts at the planned arrival. The JSON
report holds counts, rates and latency, never the target address, session
tokens, cookies or queries. Use --private-diagnostics for stage timings.

An optional cookie for a protected test site is read from the
SEARCH_LOAD_COOKIE environment variable, never from the command line.
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import re
import ssl
import statistics
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from depositarai.limits import LIMITS
from depositarai.transport.http import _NoRedirect

QUERIES = (
    "找河川水質觀測資料",
    "找 2020 到 2025 年的氣候資料",
    "找土地利用的 CSV 資料",
    "找空氣品質監測資料",
)
ARRIVAL_QUERIES = (
    QUERIES[0],
    "Find climate data from 2020 to 2025",
    QUERIES[2],
    "Find air quality monitoring data",
)
MAX_CLIENTS = 16
MAX_LEVELS = 6
MIN_DURATION_SECONDS = 10
MAX_DURATION_SECONDS = 600
# Longer than the website's 125-second upstream deadline.
REQUEST_SECONDS = 140
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_RETRY_SECONDS = 15
# The flood client ignores Retry-After but never spins without pause.
FLOOD_PAUSE_SECONDS = 0.2
ERROR_PAUSE_SECONDS = 1
# Lets the previous level's line drain before the next one starts.
SETTLE_SECONDS = 10
ORIGIN = re.compile(r"https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?")
CODE = re.compile(r"[a-z_]{1,40}")
REASONS = ("off_topic", "unsafe", "distress", "plan_unavailable")
OPERATOR_PREFIX = "/_depositar_operator"


class Site:
    """Send website requests without proxies or redirects, verifying TLS."""

    def __init__(
        self,
        origin: str,
        url: str | None = None,
        cookie: str | None = None,
        ca_file: Path | None = None,
    ):
        self.origin, self.base, self.cookie = origin, url or origin, cookie
        context = ssl.create_default_context(cafile=ca_file)
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=context),
            _NoRedirect(),
        )

    def __call__(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        token: str | None = None,
    ):
        """Return ``(status, Retry-After, body bytes)`` for one request."""
        headers = {"Origin": self.origin, "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        if self.cookie:
            headers["Cookie"] = self.cookie
        request = urllib.request.Request(
            self.base + path, data=data, method=method, headers=headers
        )
        try:
            with self.opener.open(request, timeout=REQUEST_SECONDS) as reply:
                raw = reply.read(MAX_RESPONSE_BYTES)
                return reply.status, reply.headers.get("Retry-After"), raw
        except urllib.error.HTTPError as error:
            with error:
                raw = error.read(MAX_RESPONSE_BYTES)
                return error.code, error.headers.get("Retry-After"), raw


@dataclass
class Sample:
    kind: str
    started: float
    seconds: float
    status: int
    code: str
    stages: dict = field(default_factory=dict)
    has_list: bool = False
    reason: str = ""

    @property
    def answered(self):
        return self.status == 200 and self.code != "invalid_response"

    @property
    def failed(self):
        return self.status != 429 and not self.answered


class Budget:
    """Stop every client once unexpected failures pass the limit."""

    def __init__(self, limit: int):
        self.limit, self.failures = limit, 0
        self.halt, self._lock = threading.Event(), threading.Lock()

    def fail(self):
        with self._lock:
            self.failures += 1
            if self.failures >= self.limit:
                self.halt.set()


def _decode(raw: bytes):
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError):
        return None
    return value if isinstance(value, dict) else None


def _answer_code(value: Mapping[str, Any], kind: str):
    result = value.get("result" if kind == "turn" else "overview")
    if not isinstance(result, dict):
        return "invalid_response"
    code = result.get("status")
    if kind == "overview":
        return code if code in ("ok", "none") else "invalid_response"
    version = value.get("version")
    if type(version) is not int or version < 0:
        return "invalid_response"
    if code in ("ok", "degraded", "rejected", "clarification_required"):
        return code
    return "invalid_response"


def _code(status: int, value: Mapping[str, Any] | None, kind: str):
    if not status:
        return "io"
    if value is None:
        return "invalid_response"
    if status == 200:
        return _answer_code(value, kind)
    error = value.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) and CODE.fullmatch(code) else "other"


def _stages(
    value: Mapping[str, Any] | None, *, private_diagnostics: bool = False
):
    result = (value or {}).get("result")
    timing = result.get("timing_ms") if isinstance(result, dict) else None
    if not isinstance(timing, dict):
        return {}
    return {
        name: float(ms)
        for name, ms in timing.items()
        if (private_diagnostics or name == "total")
        and CODE.fullmatch(name)
        and isinstance(ms, (int, float))
        and not isinstance(ms, bool)
        and math.isfinite(ms)
    }


def _retry_seconds(header: str | None):
    if header is None:
        return 2.0
    try:
        seconds = float(header)
    except (TypeError, ValueError):
        return 2.0
    return min(max(seconds, 1.0), MAX_RETRY_SECONDS) if seconds >= 0 else 2.0


_SiteRequest = Callable[
    [str, str, Optional[dict[str, Any]], Optional[str]],
    tuple[int, Optional[str], bytes],
]


class Client:
    """Search until ``stop_at``, or once at a scheduled arrival."""

    def __init__(
        self,
        site: _SiteRequest,
        *,
        stop_at: float,
        budget: Budget,
        offset: int = 0,
        think: float = 0.0,
        patient: bool = True,
        overview: bool = False,
        private_diagnostics: bool = False,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] | None = None,
        planned_at: float | None = None,
    ):
        self.site, self.stop_at = site, stop_at
        self.budget, self.offset, self.think = budget, offset, think
        self.patient, self.overview = patient, overview
        self.private_diagnostics = private_diagnostics
        self.api_prefix = OPERATOR_PREFIX if private_diagnostics else ""
        self.clock, self.sleep = clock, sleep or time.sleep
        self.wait = sleep or budget.halt.wait
        self.planned_at = planned_at
        self.samples: list[Sample] = []
        self.token, self.version, self.max_turns = None, 0, 0

    def _running(self):
        return self.clock() < self.stop_at and not self.budget.halt.is_set()

    def run(self):
        searches = 0
        questions = QUERIES if self.planned_at is None else ARRIVAL_QUERIES
        try:
            if self.planned_at is not None:
                self._wait_for_arrival(self.planned_at)
            while self._running():
                if self.token is None and not self._open():
                    if self.planned_at is not None:
                        break
                    self._wait(ERROR_PAUSE_SECONDS)
                    continue
                if not self._running():
                    break
                query = questions[(self.offset + searches) % len(questions)]
                outcome = self._turn(query)
                if self.planned_at is not None:
                    break
                self._pause(outcome)
                searches += 1
        except Exception:
            self.budget.halt.set()
            raise
        finally:
            self._close()

    def _wait_for_arrival(self, planned_at: float):
        # Each visitor has its own clock deadline. A slow reply cannot
        # move the next visitor's deadline or occupy its worker.
        while self._running():
            delay = planned_at - self.clock()
            if delay <= 0:
                break
            self.wait(delay)

    def _request(
        self,
        kind: str,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
    ):
        started = self.clock()
        try:
            status, retry, raw = self.site(
                method, self.api_prefix + path, body, self.token
            )
        except (OSError, ValueError, http.client.HTTPException):
            status, retry, raw = 0, None, b""
        sample = Sample(kind, started, self.clock() - started, status, "")
        return sample, retry, _decode(raw) if status else None

    def _open(self):
        self.token = None
        sample, _, value = self._request("session", "POST", "/api/session", {})
        if self.planned_at is not None:
            self.samples.append(sample)
        token = value.get("token") if value is not None else None
        if value is None or sample.status != 200 or not isinstance(token, str):
            sample.code = _code(sample.status, value, sample.kind)
            self.budget.fail()
            return False
        turns = value.get("max_turns")
        self.token, self.version = token, 0
        self.max_turns = (
            turns if type(turns) is int else LIMITS["searchQuestions"]
        )
        return True

    def _close(self):
        if self.token is not None:
            path = "/api/session"
            for attempt in range(2):
                if attempt:
                    self.sleep(ERROR_PAUSE_SECONDS)
                reply, _, body = self._request("session", "DELETE", path)
                if reply.answered and (body or {}).get("status") == "cleared":
                    break
            else:
                self.budget.fail()
            self.token = None

    def _turn(self, query: str):
        body = {"query": query, "version": self.version, "top_k": 5}
        sample, retry, value = self._request("turn", "POST", "/api/turn", body)
        sample.code = _code(sample.status, value, sample.kind)
        self.samples.append(sample)
        if sample.answered and value is not None:
            sample.has_list = isinstance(value["result"].get("search"), dict)
            message = value["result"].get("message")
            reason = value["result"].get("reason")
            if isinstance(message, dict):
                reason = message.get("code")
            if reason in REASONS and sample.code in ("degraded", "rejected"):
                sample.reason = " " + reason
            sample.stages = _stages(
                value, private_diagnostics=self.private_diagnostics
            )
            self.version = value["version"]
            if self.overview and sample.code == "ok" and _relevant(value):
                self._overview(sample.started)
            if self.version == 0 or self.version >= self.max_turns:
                self._close()
        elif sample.status in (200, 401, 409, 410):
            # The session state is unknown or gone: start a new one.
            self._close()
        if sample.failed:
            self.budget.fail()
        return sample, retry

    def _overview(self, started: float):
        if not self._running():
            code = "cut" if self.clock() >= self.stop_at else "interrupted"
            self.samples.append(Sample("overview", started, 0, 0, code))
            return
        body = {"version": self.version, "manual": True}
        sample, _, value = self._request(
            "overview", "POST", "/api/overview", body
        )
        sample.code = _code(sample.status, value, sample.kind)
        if sample.code == "ok" and value is not None:
            items = value["overview"].get("sentences")
            valid = isinstance(items, list) and bool(items)
            if not valid or value.get("version") != self.version:
                sample.code = "invalid_response"
        sample.seconds += sample.started - started
        sample.started = started
        self.samples.append(sample)
        if sample.failed:
            self.budget.fail()

    def _wait(self, seconds: float):
        remaining = self.stop_at - self.clock()
        if remaining > 0 and not self.budget.halt.is_set():
            self.wait(min(seconds, remaining))

    def _pause(self, outcome: tuple[Sample, str | None]):
        sample, retry = outcome
        if sample.failed:
            self._wait(ERROR_PAUSE_SECONDS)
        elif not self.patient:
            self._wait(FLOOD_PAUSE_SECONDS)
        elif sample.status == 429:
            self._wait(_retry_seconds(retry))
        elif self.think:
            self._wait(self.think)


def _relevant(value: Mapping[str, Any]):
    result = value.get("result")
    search = result.get("search") if isinstance(result, dict) else None
    if not isinstance(search, dict) or not search.get("relevant_count"):
        return False
    return "condition_filter_unavailable" not in search.get("warnings", [])


def percentile(values: Iterable[float], fraction: float):
    """Nearest-rank percentile, or None without values."""
    ordered = sorted(values)
    if not ordered:
        return None
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def _rounded(value: float | None, digits: int = 2):
    return None if value is None else round(value, digits)


def _stage_medians(samples: Sequence[Sample]):
    stages = {}
    for sample in samples:
        for name, ms in sample.stages.items():
            stages.setdefault(name, []).append(ms)
    return {
        name: round(statistics.median(values), 1)
        for name, values in sorted(stages.items())
    }


def _latency(samples: Sequence[Sample]):
    seconds = [sample.seconds for sample in samples]
    return {
        "p50": _rounded(percentile(seconds, 0.5)),
        "p95": _rounded(percentile(seconds, 0.95)),
        "max": _rounded(max(seconds, default=None)),
    }


def _slowest_stage(medians: Mapping[str, float]):
    # Queue time and totals are not components.
    components = [
        name
        for name in medians
        if name != "queue" and not name.endswith("total")
    ]
    return max(components, key=medians.__getitem__, default=None)


def _waits(samples: Sequence[Sample]):
    times = [s.seconds for s in samples]
    return {
        "count": len(times),
        "median": _rounded(statistics.median(times)) if times else None,
        "p95": _rounded(percentile(times, 0.95)),
    }


def summarize(samples: Sequence[Sample], window: float, overview: bool = True):
    """Return throughput, latency, 429 and degraded ratios, stage medians.

    A degraded turn is a plain search the full line answered without the
    models, so it is counted apart from completed turns.
    """
    turns = [sample for sample in samples if sample.kind == "turn"]
    answered = [sample for sample in turns if sample.answered]
    plain = [sample for sample in answered if sample.code == "degraded"]
    done = [sample for sample in answered if sample.code != "degraded"]
    busy = sum(sample.status == 429 for sample in turns)
    medians = _stage_medians(done)
    outcomes = Counter(f"{s.status} {s.code}{s.reason}" for s in turns)
    summary = {
        "turn_attempts": len(turns),
        "window_seconds": window,
        "list_seconds": _waits([s for s in answered if s.has_list]),
        "completed": len(done),
        "non_degraded_replies_per_minute": (
            _rounded(len(done) * 60 / window) if window else None
        ),
        "latency_seconds": _latency(done),
        "rejected_429": busy,
        "rejected_429_ratio": _rounded(busy / len(turns), 3) if turns else 0,
        "degraded": len(plain),
        "degraded_ratio": _rounded(len(plain) / len(turns), 3) if turns else 0,
        "degraded_latency_seconds": _latency(plain),
        "outcomes": dict(sorted(outcomes.items())),
        "server_stage_median_ms": medians,
        "slowest_stage": _slowest_stage(medians),
    }
    overviews = [sample for sample in samples if sample.kind == "overview"]
    if overview:
        summary["summary_seconds"] = _waits(
            [s for s in overviews if s.answered and s.code == "ok"]
        )
        summary["overviews"] = dict(
            sorted(Counter(f"{s.status} {s.code}" for s in overviews).items())
        )
    return summary


def _window(samples: Sequence[Sample], started: float, duration: float):
    ends = [sample.started + sample.seconds for sample in samples]
    return max([duration, *(end - started for end in ends)])


def run_clients(clients: Sequence[Client], budget: Budget):
    """Run the clients in threads; return False if the error limit hit."""
    threads = [threading.Thread(target=client.run) for client in clients]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    except KeyboardInterrupt:
        budget.halt.set()
        for thread in threads:
            if thread.ident is not None:
                thread.join()
        raise
    return not budget.halt.is_set()


def _outcome(sample: Sample):
    if sample.status == 429:
        if sample.code in ("busy", "session_capacity", "session_busy"):
            return "busy"
        return "refusal"
    if sample.failed:
        return "error"
    return {"ok": "full", "degraded": "plain"}.get(sample.code, "refusal")


def _arrival_row(client: Client, started: float, planned: float):
    row = {
        "planned_seconds": _rounded(planned - started, 3),
        "start_lag_seconds": None,
        "outcome": "skipped",
        "reply_seconds": None,
        "list_seconds": None,
    }
    if client.overview:
        row["summary_seconds"] = None
    if not client.samples:
        return row
    session, *replies = client.samples
    row["start_lag_seconds"] = _rounded(session.started - planned, 3)
    if not replies and not session.code:
        return row
    reply = replies[0] if replies else session
    row["outcome"] = _outcome(reply)
    row["reply_seconds"] = _rounded(reply.started - planned + reply.seconds, 3)
    if reply.has_list and row["outcome"] in ("full", "plain"):
        row["list_seconds"] = row["reply_seconds"]
    if client.private_diagnostics and replies:
        row["server_stage_ms"] = reply.stages
    if len(replies) == 2:
        summary = replies[1]
        row["summary_outcome"] = f"{summary.status} {summary.code}"
    if len(replies) == 2 and replies[1].code == "ok":
        overview = replies[1]
        row["summary_seconds"] = _rounded(
            overview.started - planned + overview.seconds, 3
        )
    return row


def _arrival_times(rows: Sequence[Mapping[str, Any]], key: str):
    times = [row[key] for row in rows if row[key] is not None]
    return {
        "median": _rounded(statistics.median(times), 3) if times else None,
        "max": max(times, default=None),
    }


def measure_arrivals(
    site: _SiteRequest,
    options: Mapping[str, Any],
    budget: Budget,
    clock: Callable[[], float],
    sleep: Callable[[float], None] | None,
):
    burst, steady = _arrival_counts(*options["arrivals"])
    duration = options["duration"]
    if type(duration) is not int or not (
        MIN_DURATION_SECONDS <= duration <= MAX_DURATION_SECONDS
    ):
        raise ValueError(
            f"expected duration from {MIN_DURATION_SECONDS} "
            f"to {MAX_DURATION_SECONDS} seconds"
        )
    started = clock()
    plans = [started] * burst
    plans.extend(
        started + duration * index / (steady + 1)
        for index in range(1, steady + 1)
    )
    clients = [
        Client(
            site,
            stop_at=started + duration,
            budget=budget,
            offset=index,
            overview=options["overview"],
            private_diagnostics=options["private_diagnostics"],
            clock=clock,
            sleep=sleep,
            planned_at=planned,
        )
        for index, planned in enumerate(plans)
    ]
    run_clients(clients, budget)
    rows = [
        _arrival_row(client, started, planned)
        for client, planned in zip(clients, plans, strict=True)
    ]
    counts = Counter(row["outcome"] for row in rows)
    report = {
        "arrivals": rows,
        "outcomes": dict(counts),
        "reply_seconds_by_outcome": {
            outcome: _arrival_times(
                [row for row in rows if row["outcome"] == outcome],
                "reply_seconds",
            )
            for outcome in counts
        },
        "list_seconds": _arrival_times(rows, "list_seconds"),
    }
    if options["overview"]:
        report["summary_seconds"] = _arrival_times(rows, "summary_seconds")
    return report


def measure_levels(
    site: _SiteRequest,
    options: Mapping[str, Any],
    budget: Budget,
    clock: Callable[[], float],
    sleep: Callable[[float], None] | None,
):
    report = {}
    for index, level in enumerate(options["levels"]):
        if index:
            (sleep or time.sleep)(SETTLE_SECONDS)
        started = clock()
        clients = [
            Client(
                site,
                stop_at=started + options["duration"],
                budget=budget,
                offset=number,
                overview=options["overview"],
                private_diagnostics=options["private_diagnostics"],
                clock=clock,
                sleep=sleep,
            )
            for number in range(level)
        ]
        complete = run_clients(clients, budget)
        samples = [sample for client in clients for sample in client.samples]
        duration = options["duration"] if complete else clock() - started
        window = _window(samples, started, duration)
        report[str(level)] = summarize(samples, window, options["overview"])
        if not complete:
            break
    return report


def measure_flood(
    site: _SiteRequest,
    options: Mapping[str, Any],
    budget: Budget,
    clock: Callable[[], float],
    sleep: Callable[[float], None] | None,
):
    started = clock()
    common = {
        "stop_at": started + options["duration"],
        "budget": budget,
        "overview": options["overview"],
        "private_diagnostics": options["private_diagnostics"],
        "clock": clock,
        "sleep": sleep,
    }
    flood = Client(site, patient=False, **common)
    probe = Client(site, offset=1, think=options["think"], **common)
    complete = run_clients([flood, probe], budget)
    duration = options["duration"] if complete else clock() - started
    return {
        name: summarize(
            client.samples,
            _window(client.samples, started, duration),
            options["overview"],
        )
        for name, client in (("flood", flood), ("probe", probe))
    }


def _ai_summary(site: _SiteRequest):
    status, _, raw = site("GET", "/trace-policy.json", None, None)
    policy = _decode(raw) or {}
    features = policy.get("features", {"ai_summary": True})
    flag = features.get("ai_summary") if isinstance(features, dict) else None
    if status == 200 and "available" in policy and isinstance(flag, bool):
        return flag
    raise ValueError("Cannot read the site's summary setting.")


def measure(
    site: _SiteRequest,
    options: Mapping[str, Any],
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] | None = None,
):
    """Run the selected scenarios and return a report without secrets."""
    budget = Budget(options["max_errors"])
    available = _ai_summary(site)
    options = {**options, "overview": available and options["overview"]}
    scheduled = options.get("arrivals") is not None
    keys = ["scenario", "duration", "overview", "max_errors"]
    keys.append("private_diagnostics")
    keys.extend(["arrivals"] if scheduled else ["levels", "think"])
    report = {
        "tool": "measure_search_capacity",
        "ai_summary": available,
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "stage_timing": (
            "private_diagnostics"
            if options["private_diagnostics"]
            else "not_measured"
        ),
        "parameters": {key: options[key] for key in keys},
    }
    if scheduled:
        report.update(measure_arrivals(site, options, budget, clock, sleep))
    else:
        scenario = options["scenario"]
        if scenario in ("levels", "all"):
            report["levels"] = measure_levels(
                site, options, budget, clock, sleep
            )
        if scenario in ("flood", "all") and not budget.halt.is_set():
            report["flood"] = measure_flood(
                site, options, budget, clock, sleep
            )
    report["stopped_by_error_limit"] = budget.halt.is_set()
    return report


def _levels(value: str):
    try:
        levels = [int(part) for part in value.split(",")]
    except ValueError:
        raise argparse.ArgumentTypeError("levels must be integers") from None
    if not 1 <= len(levels) <= MAX_LEVELS or not all(
        1 <= level <= MAX_CLIENTS for level in levels
    ):
        raise argparse.ArgumentTypeError(
            f"up to {MAX_LEVELS} levels of 1 to {MAX_CLIENTS} clients"
        )
    return levels


def _arrival_counts(burst: int, steady: int):
    if any(type(n) is not int or n < 0 for n in (burst, steady)):
        raise ValueError("expected nonnegative BURST,STEADY counts")
    if not 1 <= burst + steady <= MAX_CLIENTS:
        raise ValueError(f"expected 1 to {MAX_CLIENTS} visitors in total")
    return burst, steady


def _arrivals(value: str):
    if not re.fullmatch(r"[0-9]+,[0-9]+", value):
        raise argparse.ArgumentTypeError("expected BURST,STEADY counts")
    burst, steady = value.split(",")
    try:
        return _arrival_counts(int(burst), int(steady))
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _origin(value: str):
    if ORIGIN.fullmatch(value) is None:
        raise argparse.ArgumentTypeError("expected scheme://host[:port]")
    return value


def _bounded(kind: Callable[[str], float], low: float, high: float):
    def parse(value: str):
        number = kind(value)
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f"expected {low} to {high}")
        return number

    return parse


def parse_arguments(argv: Sequence[str] | None = None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--origin", required=True, type=_origin, help="website origin"
    )
    parser.add_argument(
        "--url", type=_origin, help="base URL, when it differs from --origin"
    )
    parser.add_argument(
        "--scenario",
        choices=("levels", "flood", "all"),
        help="run client levels, a flood, or both",
    )
    parser.add_argument(
        "--levels",
        type=_levels,
        help="comma-separated client counts for the levels test",
    )
    parser.add_argument(
        "--arrivals",
        type=_arrivals,
        metavar="BURST,STEADY",
        help="one search each, BURST at the start and STEADY evenly spaced",
    )
    parser.add_argument(
        "--duration",
        type=_bounded(int, MIN_DURATION_SECONDS, MAX_DURATION_SECONDS),
        default=60,
        help="seconds per level, flood or arrival schedule",
    )
    parser.add_argument(
        "--think",
        type=_bounded(float, 0, 60),
        help="pause between the probe client's searches",
    )
    parser.add_argument(
        "--max-errors",
        type=_bounded(int, 1, 1000),
        default=20,
        help="stop everything after this many unexpected failures",
    )
    parser.add_argument(
        "--overview",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="request AI summaries when available (default)",
    )
    parser.add_argument(
        "--private-diagnostics",
        action="store_true",
        help="use the private operator API to measure server stages",
    )
    parser.add_argument(
        "--ca-file", type=Path, help="CA certificate file for the test site"
    )
    parser.add_argument("--output", type=Path, help="new file for the report")
    args = parser.parse_args(argv)
    if args.arrivals is not None:
        if any(
            value is not None
            for value in (args.scenario, args.levels, args.think)
        ):
            parser.error(
                "--arrivals replaces --scenario, --levels and --think"
            )
        args.scenario = "arrivals"
    else:
        args.scenario = args.scenario or "all"
        args.levels = args.levels or [1, 2, 4, 8]
        if args.think is None:
            args.think = 5.0
    return args


def main(argv: Sequence[str] | None = None):
    args = parse_arguments(argv)
    options = vars(args)
    if args.output is not None and args.output.exists():
        print("Choose a new report file.", file=sys.stderr)
        return 1
    if args.arrivals is None:
        runs = len(args.levels) if args.scenario != "flood" else 0
        runs += args.scenario != "levels"
        description = f"{args.scenario}: levels {args.levels}"
    else:
        runs = 1
        burst, steady = args.arrivals
        description = f"arrivals with {burst} together and {steady} spaced"
    # Allow one in-flight request and session cleanup. Socket timeouts
    # don't bound the total time of a response.
    estimate = runs * (args.duration + 2 * REQUEST_SECONDS + SETTLE_SECONDS)
    print(
        f"measuring {description}, "
        f"{args.duration} s each, estimated {estimate} s",
        file=sys.stderr,
    )
    if not args.private_diagnostics:
        print("Server stages not measured in public mode.", file=sys.stderr)
    site = Site(
        args.origin,
        args.url,
        os.environ.get("SEARCH_LOAD_COOKIE"),
        args.ca_file,
    )
    try:
        report = measure(site, options)
    except (OSError, ValueError, http.client.HTTPException):
        print("Cannot read the site's summary setting.", file=sys.stderr)
        return 1
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output is None:
        sys.stdout.write(text)
    else:
        descriptor = os.open(
            args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
    return 1 if report["stopped_by_error_limit"] else 0
