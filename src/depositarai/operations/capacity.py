"""Measure website search capacity with a few bounded, concurrent clients.

Run it only against a test site you may load, inside an agreed window. Each
client opens its own search session and sends searches back to back for a
fixed time. A client that receives busy waits its Retry-After, as the
website does; the flood client in the fairness scenario does not. The JSON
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
MAX_CLIENTS = 16
MAX_LEVELS = 6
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
    """One person who searches until ``stop_at``, in one session at a time."""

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
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.site, self.stop_at = site, stop_at
        self.budget, self.offset, self.think = budget, offset, think
        self.patient, self.overview = patient, overview
        self.private_diagnostics = private_diagnostics
        self.api_prefix = OPERATOR_PREFIX if private_diagnostics else ""
        self.clock, self.sleep = clock, sleep
        self.samples = []
        self.token, self.version, self.max_turns = None, 0, 0

    def _running(self):
        return self.clock() < self.stop_at and not self.budget.halt.is_set()

    def run(self):
        searches = 0
        try:
            while self._running():
                if self.token is None and not self._open():
                    self._wait(ERROR_PAUSE_SECONDS)
                    continue
                if not self._running():
                    break
                query = QUERIES[(self.offset + searches) % len(QUERIES)]
                self._pause(self._turn(query))
                searches += 1
        finally:
            self._close()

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
        token = value.get("token") if value is not None else None
        if value is None or sample.status != 200 or not isinstance(token, str):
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
            self._request("session", "DELETE", "/api/session")
            self.token = None

    def _turn(self, query: str):
        body = {"query": query, "version": self.version, "top_k": 5}
        sample, retry, value = self._request("turn", "POST", "/api/turn", body)
        sample.code = _code(sample.status, value, sample.kind)
        self.samples.append(sample)
        if sample.answered and value is not None:
            sample.stages = _stages(
                value, private_diagnostics=self.private_diagnostics
            )
            self.version = value["version"]
            if (
                self.overview
                and sample.code == "ok"
                and _relevant(value)
                and self._running()
            ):
                self._overview()
            if self.version == 0 or self.version >= self.max_turns:
                self._close()
        elif sample.status in (200, 401, 409, 410):
            # The session state is unknown or gone: start a new one.
            self._close()
        return sample, retry

    def _overview(self):
        body = {"version": self.version}
        sample, _, value = self._request(
            "overview", "POST", "/api/overview", body
        )
        sample.code = _code(sample.status, value, sample.kind)
        self.samples.append(sample)
        if sample.failed:
            self.budget.fail()

    def _wait(self, seconds: float):
        remaining = self.stop_at - self.clock()
        if remaining > 0 and not self.budget.halt.is_set():
            self.sleep(min(seconds, remaining))

    def _pause(self, outcome: tuple[Sample, str | None]):
        sample, retry = outcome
        if sample.status == 429:
            self._wait(
                _retry_seconds(retry) if self.patient else FLOOD_PAUSE_SECONDS
            )
        elif not sample.failed:
            if self.think:
                self._wait(self.think)
        else:
            self.budget.fail()
            self._wait(ERROR_PAUSE_SECONDS)


def _relevant(value: Mapping[str, Any]):
    result = value.get("result")
    search = result.get("search") if isinstance(result, dict) else None
    return isinstance(search, dict) and bool(search.get("relevant_count"))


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


def summarize(samples: Sequence[Sample], window: float):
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
    summary = {
        "turn_attempts": len(turns),
        "completed": len(done),
        "non_degraded_replies_per_minute": _rounded(len(done) * 60 / window),
        "latency_seconds": _latency(done),
        "rejected_429": busy,
        "rejected_429_ratio": _rounded(busy / len(turns), 3) if turns else 0,
        "degraded": len(plain),
        "degraded_ratio": _rounded(len(plain) / len(turns), 3) if turns else 0,
        "degraded_latency_seconds": _latency(plain),
        "outcomes": dict(
            sorted(Counter(f"{s.status} {s.code}" for s in turns).items())
        ),
        "server_stage_median_ms": medians,
        "slowest_stage": _slowest_stage(medians),
    }
    overviews = [sample for sample in samples if sample.kind == "overview"]
    if overviews:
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
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return not budget.halt.is_set()


def measure_levels(
    site: _SiteRequest,
    options: Mapping[str, Any],
    budget: Budget,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
):
    report = {}
    for index, level in enumerate(options["levels"]):
        if index:
            sleep(SETTLE_SECONDS)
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
        report[str(level)] = summarize(
            samples, _window(samples, started, options["duration"])
        )
        if not complete:
            break
    return report


def measure_flood(
    site: _SiteRequest,
    options: Mapping[str, Any],
    budget: Budget,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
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
    run_clients([flood, probe], budget)
    return {
        name: summarize(
            client.samples,
            _window(client.samples, started, options["duration"]),
        )
        for name, client in (("flood", flood), ("probe", probe))
    }


def measure(
    site: _SiteRequest,
    options: Mapping[str, Any],
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
):
    """Run the selected scenarios and return a report without secrets."""
    budget = Budget(options["max_errors"])
    report = {
        "tool": "measure_search_capacity",
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "stage_timing": (
            "private_diagnostics"
            if options["private_diagnostics"]
            else "not_measured"
        ),
        "parameters": {
            key: options[key]
            for key in (
                "scenario",
                "levels",
                "duration",
                "think",
                "overview",
                "max_errors",
            )
        },
    }
    if options["scenario"] in ("levels", "all"):
        report["levels"] = measure_levels(site, options, budget, clock, sleep)
    if options["scenario"] in ("flood", "all") and not budget.halt.is_set():
        report["flood"] = measure_flood(site, options, budget, clock, sleep)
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
        "--scenario", choices=("levels", "flood", "all"), default="all"
    )
    parser.add_argument("--levels", type=_levels, default=[1, 2, 4, 8])
    parser.add_argument(
        "--duration",
        type=_bounded(int, 10, MAX_DURATION_SECONDS),
        default=60,
        help="seconds per level and for the flood scenario",
    )
    parser.add_argument(
        "--think",
        type=_bounded(float, 0, 60),
        default=5.0,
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
        action="store_true",
        help="also request the AI overview, as the website does",
    )
    parser.add_argument(
        "--private-diagnostics",
        action="store_true",
        help="use the private operator API to measure server stages",
    )
    parser.add_argument("--ca-file", type=Path)
    parser.add_argument("--output", type=Path, help="new file for the report")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None):
    args = parse_arguments(argv)
    options = vars(args)
    runs = len(args.levels) if args.scenario != "flood" else 0
    runs += args.scenario != "levels"
    # Allow one in-flight request and session cleanup. Socket timeouts
    # don't bound the total time of a response.
    estimate = runs * (args.duration + 2 * REQUEST_SECONDS + SETTLE_SECONDS)
    print(
        f"measuring {args.scenario}: levels {args.levels}, "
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
    report = measure(site, options)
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
