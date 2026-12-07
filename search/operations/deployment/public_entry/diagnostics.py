"""Bounded diagnostics for a public entry deployment failure."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import errno
import re
import subprocess
import time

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
# Select metadata in Docker itself. Health check Output, container logs and
# environment values can all contain credentials or request data.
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
    '"ports":{{json .NetworkSettings.Ports}}}'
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
        number = error.errno if type(error.errno) is int else None
        return {"errno": errno.errorcode.get(number)}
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


def _inspect_services(target, runner):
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
    return {
        role: _service(row, configs[role]) for role, row in services.items()
    }


def capture(target, runner):
    """Return fixed fields for each known service, even if Docker is down."""
    try:
        observed = _inspect_services(target, runner)
    except (ValueError, AttributeError, KeyError, TypeError, RecursionError):
        observed = None
    missing = {"state": "absent" if observed is not None else "unknown"}
    return {
        role: (observed or {}).get(role, missing)
        for role in sorted(target["compose"]["services"])
    }
