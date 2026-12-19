"""Bounded diagnostics for a public entry deployment failure."""

import errno
import json
import re
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import preflight

STATE_VALUES = frozenset(
    {
        "created",
        "restarting",
        "running",
        "removing",
        "paused",
        "exited",
        "dead",
    }
)
HEALTH_VALUES = frozenset({"starting", "healthy", "unhealthy", "none"})
LOG_TAIL = 20
LOG_EVENTS = 5
NGINX_EVENTS = (
    (r"(?:nginx|openresty): \[emerg\] bind\(", "nginx_bind_failed"),
    (
        r"(?:nginx|openresty): \[emerg\] cannot load certificate",
        "nginx_tls_failed",
    ),
    (
        r"(?:nginx|openresty): \[emerg\] host not found",
        "nginx_upstream_missing",
    ),
    (r"(?:nginx|openresty): \[emerg\] ", "nginx_start_failed"),
)
TEXT_EVENTS = {
    "public-edge": NGINX_EVENTS,
    "public-frontend": NGINX_EVENTS,
    "public-entry": NGINX_EVENTS,
    "quota-redis": (
        (r"^quota_redis_disk_capacity$", "redis_disk_capacity"),
        (r"\d+:[A-Z] .{24} # Failed listening", "redis_bind_failed"),
        (r"\d+:[A-Z] .{24} \* Ready to accept", "redis_ready"),
        (r"\*\*\* FATAL CONFIG FILE ERROR", "redis_config_failed"),
    ),
    "public-web": (
        (
            r"ERROR:\s+Application startup failed\. Exiting\.$",
            "bff_start_failed",
        ),
        (r"INFO:\s+Application startup complete\.$", "bff_ready"),
    ),
    "antibot": (
        (
            r"\d{4}/\d\d/\d\d \d\d:\d\d:\d\d SetupListener\(",
            "anubis_bind_failed",
        ),
        (
            r"\d{4}/\d\d/\d\d \d\d:\d\d:\d\d can't parse policy file:",
            "anubis_policy_failed",
        ),
    ),
}
ANUBIS_EVENTS = {
    ("INFO", "starting up Anubis"): "anubis_starting",
    ("INFO", "listening"): "anubis_ready",
    ("ERROR", "can't serve metrics server"): "anubis_metrics_failed",
}
# Select inspect metadata in Docker and project log events separately.
SUMMARY_FORMAT = (
    '{"id":{{json .Id}},'
    '"role":{{json (index .Config.Labels "com.docker.compose.service")}},'
    '"project":{{json (index .Config.Labels "com.docker.compose.project")}},'
    '"state":{{json .State.Status}},"exit_code":{{json .State.ExitCode}},'
    '"health":{{if .State.Health}}{{json .State.Health.Status}}'
    '{{else}}"none"{{end}},"health_checks":['
    "{{if .State.Health}}{{range $i, $check := .State.Health.Log}}"
    '{{if $i}},{{end}}{"exit_code":{{json $check.ExitCode}},'
    '"finished_at_utc":{{json $check.End}}}{{end}}{{end}}],'
    '"ports":{{json .NetworkSettings.Ports}},'
    '"logging":{{json .HostConfig.LogConfig}}}'
)


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class Attempt:
    stage: str
    services: tuple[str, ...]
    started_at_utc: str = field(default_factory=utc_now)
    started_at: float = field(default_factory=time.monotonic)
    attempted: set[str] = field(default_factory=set)

    def enter(self, stage, services=()):
        self.stage = stage
        self.services = tuple(services)

    def timing(self):
        return {
            "started_at_utc": self.started_at_utc,
            "failed_at_utc": utc_now(),
            "elapsed_ms": int((time.monotonic() - self.started_at) * 1000),
        }


class ReadinessError(ValueError):
    def __init__(self, probe, check, status=None):
        super().__init__("public_entry_http_acceptance_failed")
        self.probe = probe
        self.check = check
        self.status = status

    def details(self):
        return {
            "probe": self.probe,
            "check": self.check,
            "http_status": (
                self.status
                if type(self.status) is int and 100 <= self.status <= 599
                else None
            ),
        }


def _exit_code(value):
    return value if type(value) is int and -255 <= value <= 255 else None


def command_failure(error):
    if isinstance(error, subprocess.CalledProcessError):
        return {"exit_code": _exit_code(error.returncode), "timed_out": False}
    if isinstance(error, subprocess.TimeoutExpired):
        return {"exit_code": None, "timed_out": True}
    if isinstance(error, OSError):
        number = error.errno
        return {
            "errno": errno.errorcode.get(number)
            if type(number) is int
            else None
        }
    return {}


def _timestamp(value):
    if type(value) is not str:
        return None
    match = re.fullmatch(
        r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)",
        value,
        flags=re.ASCII,
    )
    if match is None:
        return None
    clock, fraction, offset = match.groups()
    micros = (fraction or "").ljust(6, "0")[:6]
    zone = "+00:00" if offset == "Z" else offset
    try:
        return (
            datetime.fromisoformat(f"{clock}.{micros}{zone}")
            .astimezone(timezone.utc)
            .isoformat()
        )
    except (ValueError, OverflowError):
        return None


def _port_status(actual, configured):
    if not configured:
        return (
            "unexpected" if any((actual or {}).values()) else "not_configured"
        )
    expected = {
        f"{port['target']}/{port['protocol']}": [
            {"HostIp": port["host_ip"], "HostPort": port["published"]}
        ]
        for port in configured
    }
    published = {k: v for k, v in (actual or {}).items() if v}
    if not published:
        return "missing"
    return "matched" if published == expected else "unexpected"


def _service(row, config):
    state, health = row.get("state"), row.get("health")
    return {
        "state": state if state in STATE_VALUES else "unknown",
        "health": health if health in HEALTH_VALUES else "unknown",
        "exit_code": _exit_code(row.get("exit_code")),
        "health_checks": [
            {
                "exit_code": _exit_code(check.get("exit_code")),
                "finished_at_utc": _timestamp(check.get("finished_at_utc")),
            }
            for check in row.get("health_checks", [])[-5:]
        ],
        "port_mapping": _port_status(row.get("ports"), config.get("ports")),
    }


def _anubis_event(message):
    try:
        record = json.loads(message)
        return ANUBIS_EVENTS.get((record["level"], record["msg"]))
    except (ValueError, TypeError, KeyError, RecursionError):
        return None


def _log_event(role, line):
    if len(line) > 8192:
        return None
    stamp, _, message = line.decode("utf-8", errors="replace").partition(" ")
    timestamp = _timestamp(stamp)
    if timestamp is None:
        return None
    code = next(
        (
            code
            for pattern, code in TEXT_EVENTS[role]
            if re.match(pattern, message)
        ),
        None,
    )
    if code is None and role == "antibot" and message.startswith("{"):
        code = _anubis_event(message)
    if code is not None:
        return {"event": code, "at_utc": timestamp}
    return None


def _service_logs(role, identifier, runner):
    if role not in TEXT_EVENTS:
        return {"status": "unsupported", "events": []}
    try:
        stdout, stderr = preflight._capture(
            runner,
            [
                "docker",
                "logs",
                "--timestamps",
                "--tail",
                str(LOG_TAIL),
                identifier,
            ],
            timeout=3,
        )
    except preflight.PublicEntryPreflightError:
        return {"status": "unavailable", "events": []}
    events = [
        event
        for pipe in (stdout, stderr)
        for line in pipe.splitlines()[-LOG_TAIL:]
        if (event := _log_event(role, line)) is not None
    ]
    events.sort(key=lambda event: event["at_utc"])
    return {"status": "captured", "events": events[-LOG_EVENTS:]}


def service_rows(target, runner):
    compose = target["compose"]
    configs = compose["services"]
    ids = (
        preflight._output(
            runner,
            [
                "docker",
                "compose",
                "-f",
                target["compose_file"],
                "ps",
                "--all",
                "--quiet",
                "--no-trunc",
                *sorted(configs),
            ],
        )
        .decode("ascii")
        .splitlines()
    )
    if len(ids) > len(configs) or not all(
        preflight.IDENTIFIER.fullmatch(identifier) for identifier in ids
    ):
        raise ValueError
    if not ids:
        return {}
    rows = preflight._objects(
        preflight._output(
            runner, ["docker", "inspect", "--format", SUMMARY_FORMAT, *ids]
        )
    )
    services = {row["role"]: row for row in rows}
    if (
        len(rows) != len(ids)
        or len(services) != len(ids)
        or {row["id"] for row in rows} != set(ids)
        or not services.keys() <= configs.keys()
        or any(row["project"] != compose["name"] for row in rows)
    ):
        raise ValueError
    return services


def _inspect_services(target, runner, *, include_logs):
    services = service_rows(target, runner)
    configs = target["compose"]["services"]
    summary = {
        role: _service(row, configs[role]) for role, row in services.items()
    }
    if include_logs:
        for role, row in services.items():
            summary[role]["logs"] = _service_logs(role, row["id"], runner)
    return summary


def capture(target, runner, *, include_logs=False):
    """Return fixed fields for each known service, even if Docker is down."""
    try:
        observed = _inspect_services(target, runner, include_logs=include_logs)
    except (ValueError, AttributeError, KeyError, TypeError, RecursionError):
        observed = None
    missing = {"state": "absent" if observed is not None else "unknown"}
    return {
        role: (observed or {}).get(role, missing)
        for role in sorted(target["compose"]["services"])
    }
