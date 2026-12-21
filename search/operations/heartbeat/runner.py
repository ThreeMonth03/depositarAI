"""Run fresh read-only probes and deliver fixed-code heartbeat payloads."""

from __future__ import annotations

import fcntl
import http.client
import os
import re
import socket
import ssl
import subprocess
import sys
from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from search.operations.deployment.frontend import health
from search.operations.heartbeat import incident, settings, units
from search.operations.shared import private_io, refresh_status
from search.serialization import canonical_json, strict_json

_RECEIPT_SIZE = 4096
_RECEIPT = "delivery.json"
_RETRYABLE = frozenset(
    {"dns_error", "timeout", "network_error", "server_error"}
)
_DELIVERY_CODES = _RETRYABLE | {
    "tls_error",
    "http_error",
    "response_rejected",
    "delivered",
}
_STATE_UNAVAILABLE = "heartbeat_state_unavailable"
_PROBE_NETWORK = frozenset(
    {"dns_error", "timeout", "network_error", "tls_error"}
)
_PROBE_CODES = frozenset(
    {
        "ok",
        "health_failed",
        "homepage_failed",
        "checker_timeout",
        "checker_dns_error",
        "checker_network_error",
        "checker_tls_error",
        _STATE_UNAVAILABLE,
    }
)
_TIMESTAMP = re.compile(r"[0-9]{4}(-[0-9]{2}){2}T[0-9]{2}(:[0-9]{2}){2}Z")


@dataclass(frozen=True)
class Probe:
    origin: str
    homepage: bool
    ca: str | None = None


class HeartbeatBusy(Exception):
    """A prior heartbeat already holds the state lock."""


def _connection(url, timeout, ca=None):
    if url.scheme == "https":
        return http.client.HTTPSConnection(
            url.hostname,
            url.port,
            timeout=timeout,
            context=ssl.create_default_context(cadata=ca),
        )
    # The only HTTP probe in production is the host's fixed loopback gateway.
    return http.client.HTTPConnection(url.hostname, url.port, timeout=timeout)


def _get(connection, path, limit):
    connection.request("GET", path)
    with connection.getresponse() as response:
        if response.status != 200:
            return b""
        return response.read(limit + 1)


def _asset_ok(connection, path):
    try:
        connection.request("GET", path)
        with connection.getresponse() as response:
            return health.asset_error(response, path.rsplit(".", 1)[1]) is None
    finally:
        connection.close()


def _website_ok(connection):
    body = _get(connection, "/", health.DOCUMENT_LIMIT)
    if len(body) > health.DOCUMENT_LIMIT:
        return False
    try:
        paths = health.homepage_assets(body)
    except ValueError:
        return False
    return all(_asset_ok(connection, path) for path in paths)


def _probe(task):
    origin = urlsplit(task["origin"])
    with closing(_connection(origin, task["timeout"], task.get("ca"))) as conn:
        body = _get(conn, "/healthz", 4096)
        if len(body) > 4096 or not health.health_ok(body):
            return "health_failed"
        if task["homepage"] and not _website_ok(conn):
            return "homepage_failed"
    return "ok"


def _post(task):
    url = urlsplit(task["url"])
    code = task["code"]
    status = "success" if code == "ok" else "fail"
    path = url.path if status == "success" else url.path + "/fail"
    payload = {"status": status, "code": code}
    if "checks" in task:
        payload["checks"] = task["checks"]
    with closing(_connection(url, task["timeout"])) as conn:
        conn.request(
            "POST",
            path,
            body=canonical_json(payload),
            headers={"Content-Type": "application/json"},
        )
        with conn.getresponse() as response:
            if 200 <= response.status < 300:
                if response.read(3) == b"OK" and response.length in (0, None):
                    return "delivered"
                return "response_rejected"
            return "server_error" if response.status >= 500 else "http_error"


def _network_call(task):
    try:
        return _probe(task) if task["action"] == "probe" else _post(task)
    except socket.gaierror:
        return "dns_error"
    except TimeoutError:
        return "timeout"
    except ssl.SSLError:
        return "tls_error"
    except (OSError, ValueError, http.client.HTTPException):
        return "network_error"


def worker_main():
    """Keep network exception details and the secret out of process output."""
    try:
        code = _network_call(strict_json(sys.stdin.buffer.read(128 * 1024)))
    except Exception:  # noqa: BLE001
        # The worker maps every probe failure to its fixed result code.
        code = "network_error"
    print(code)


def host_worker():
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from search.operations.heartbeat.runner import worker_main; "
        "worker_main()"
    )
    root = Path(__file__).resolve().parents[3]
    return [sys.executable, "-I", "-S", "-B", "-c", code, str(root)]


def _call(worker, task, timeout, codes):
    if timeout <= 0:
        return "timeout"
    # Socket timeouts do not bound DNS resolution or a slowly dripped reply.
    try:
        result = subprocess.run(
            worker,
            input=canonical_json({**task, "timeout": timeout}),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError:
        return "network_error"
    code = result.stdout.decode("ascii", "replace").strip()
    return (
        code if result.returncode == 0 and code in codes else "network_error"
    )


def _probe_code(worker, origin, homepage, ca, budget):
    code = _call(
        worker,
        {"action": "probe", "origin": origin, "homepage": homepage, "ca": ca},
        budget,
        _PROBE_CODES | _PROBE_NETWORK,
    )
    return code if code in _PROBE_CODES else "checker_" + code


def _deliver(worker, url, code, deadline, *, checks=None):
    task = {"action": "ping", "url": url, "code": code}
    if checks is not None:
        task["checks"] = checks
    result = _call(worker, task, (deadline - monotonic()) / 2, _DELIVERY_CODES)
    if result in _RETRYABLE:
        result = _call(worker, task, deadline - monotonic(), _DELIVERY_CODES)
    return result


def _timestamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _valid_timestamp(value):
    if type(value) is not str or not _TIMESTAMP.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        return False
    return True


def _valid_pair(record, fields):
    return (
        type(record) is dict
        and record.keys() == fields
        and _valid_timestamp(record["time"])
        and type(record["code"]) is str
        and record["code"] in (_PROBE_CODES | refresh_status.ALERT_CODES)
        and record["status"]
        == ("success" if record["code"] == "ok" else "fail")
    )


def _valid_attempt(record):
    return (
        _valid_pair(record, {"time", "status", "code", "delivery"})
        and type(record["delivery"]) is str
        and record["delivery"] in _DELIVERY_CODES
    )


def validate_receipt(value):
    if (
        type(value) is not dict
        or value.keys() != {"last_attempt", "last_sent"}
        or not _valid_attempt(value["last_attempt"])
        or (
            value["last_sent"] is not None
            and not _valid_pair(value["last_sent"], {"time", "status", "code"})
        )
    ):
        raise ValueError("heartbeat_receipt_invalid")
    return value


def _previous_sent(fd):
    try:
        return _read_receipt(fd)["last_sent"]
    except (ValueError, OSError, RecursionError):
        return None


def _read_receipt(fd):
    return validate_receipt(
        strict_json(
            private_io.read_file(
                fd, _RECEIPT, mode=0o600, max_bytes=_RECEIPT_SIZE
            )
        )
    )


def delivery_status(root):
    try:
        fd = private_io.open_directory(root)
        try:
            return {"state": "available", **_read_receipt(fd)}
        finally:
            os.close(fd)
    except FileNotFoundError:
        return {"state": "no_receipt"}
    except (OSError, ValueError, RecursionError):
        return {"state": "receipt_unavailable"}


def _save_delivery(fd, code, delivery):
    status = "success" if code == "ok" else "fail"
    record = {"status": status, "code": code, "time": _timestamp()}
    last_sent = record if delivery == "delivered" else None
    if last_sent is None and fd is not None:
        last_sent = _previous_sent(fd)
    receipt = {
        "last_attempt": {**record, "delivery": delivery},
        "last_sent": last_sent,
    }
    if fd is not None:
        private_io.write_json(
            fd, _RECEIPT, receipt, replace=True, max_bytes=_RECEIPT_SIZE
        )
    return receipt


def _observe(fd, root, code, homepage):
    private_io.verify_directory(fd, root)
    child = _open_state_child(fd, "incident")
    try:
        fcntl.flock(child, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return incident.observe_live(
            child,
            observed_at=_timestamp(),
            healthy=code == "ok",
            frontend_checked=homepage,
        )
    finally:
        os.close(child)


def _open_state_child(parent, name):
    try:
        return private_io.open_child_directory(parent, name, create=True)
    except FileExistsError:
        return private_io.open_child_directory(parent, name)


def _open_state_parent(path):
    try:
        return private_io.open_directory(path)
    except FileNotFoundError:
        parent = private_io.open_directory(path.parent)
        try:
            return _open_state_child(parent, path.name)
        finally:
            os.close(parent)


def open_state(root):
    """Create or validate the private heartbeat state beneath its parent."""
    parent = _open_state_parent(root.parent)
    try:
        return _open_state_child(parent, root.name)
    finally:
        os.close(parent)


def _lock_state(fd):
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise HeartbeatBusy("heartbeat_busy") from None


def run_once(root, worker, url, probe, timeout, *, refresh_check=None):
    """Probe and send an observation without contacting runtime controls."""
    started = monotonic()
    deadline = started + timeout * 0.9
    try:
        fd = open_state(root)
    except (OSError, ValueError):
        delivery = _deliver(worker, url, _STATE_UNAVAILABLE, deadline)
        return {
            **_save_delivery(None, _STATE_UNAVAILABLE, delivery),
            "transitions": [],
        }
    try:
        _lock_state(fd)
        budget = started + timeout * 0.5 - monotonic()
        code = _probe_code(
            worker, probe.origin, probe.homepage, probe.ca, budget
        )
        transitions = []
        # A damaged local observer cannot silence the independent ping.
        with suppress(OSError, ValueError):
            transitions = _observe(fd, root, code, probe.homepage)
        checks = None
        if refresh_check is not None:
            refresh_code = refresh_check()
            checks = {"frontend": code, "refresh": refresh_code}
            if code == "ok":
                code = refresh_code
        delivery = _deliver(worker, url, code, deadline, checks=checks)
        return {
            **_save_delivery(fd, code, delivery),
            "transitions": transitions,
            **({"checks": checks} if checks is not None else {}),
        }
    finally:
        os.close(fd)


def vm_main():
    """Run on the office VM from the installed bundle and private files."""
    if sys.argv[1:] == ["worker"]:
        return worker_main()
    root = Path(sys.argv[0]).resolve().parent
    if sys.argv[1:] == ["status"]:
        print(canonical_json(delivery_status(root / "state")).decode().strip())
        return 0
    try:
        result = _vm_run(root)
    except (settings.HeartbeatSettingsError, HeartbeatBusy) as error:
        print(error)
        return 1
    except Exception:  # noqa: BLE001
        # The VM CLI reports unexpected failure with a fixed code.
        print("heartbeat_run_failed")
        return 1
    print(canonical_json(result).decode("ascii").strip())
    return int(result["last_attempt"]["delivery"] != "delivered")


def _vm_run(root):
    fd = private_io.open_directory(root)
    try:
        config = strict_json(
            private_io.read_file(fd, "probe.json", mode=0o600, max_bytes=65536)
        )
        if config.pop("managed_by", None) != units.VM_OWNER:
            raise ValueError("heartbeat_install_directory_unsafe")
        raw = private_io.read_file(
            fd, "urls.json", mode=0o600, max_bytes=settings.URL_LIMIT
        )
    finally:
        os.close(fd)
    urls = settings.decode_urls(
        raw,
        settings.allowed_hosts(config["allowed_hosts"]),
        ("office_vm",),
        marker=units.VM_OWNER,
    )
    worker = [sys.executable, "-I", "-S", "-B", sys.argv[0], "worker"]
    schedule = settings.schedule(
        config["schedule"], settings.OFFICE_CHECK_NAME
    )
    return run_once(
        root / "state",
        worker,
        urls["office_vm"],
        Probe(settings.office_origin(config["origin"]), True, config["ca"]),
        schedule.timeout_seconds,
    )
