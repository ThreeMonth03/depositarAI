#!/usr/bin/env python3
"""Report the website or the nightly refresh to Healthchecks.

A systemd user timer runs this every five minutes: ``website`` on the machine
in front and ``refresh`` on the site host. The website check needs only the
standard library unless it also watches the front certificates.
"""

import json
import os
import re
import signal
import ssl
import sys
from http.client import HTTPException, HTTPSConnection, IncompleteRead
from pathlib import Path
from urllib.parse import urlsplit

TIMEOUT = 10
# systemd stops the run after two minutes, so both steps must fit in that.
CHECK_SECONDS, REPORT_SECONDS = 60, 30
# Healthchecks shows this link in the alarm.
HELP = (
    "https://github.com/ThreeMonth03/depositarAI/blob/main/"
    "docs/guide/operations/alarms.md#checks-from-outside"
)
MAX_BYTES = 4 * 1024 * 1024
PING_URL = re.compile(
    r"https://hc-ping\.com/"
    r"([0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}|[A-Za-z0-9_-]{22}/[a-z0-9_-]+)"
)
ASSET = re.compile(rb'(?:src|href)="(/assets/[A-Za-z0-9_-]+\.(js|css))"')
ASSET_TYPES = {
    b"css": {"text/css"},
    b"js": {"application/javascript", "text/javascript"},
}


class StalledError(Exception):
    """A step ran out of time. Socket code would swallow an OSError."""


def stop(*_):
    raise StalledError


def fetch(url, method="GET", body=None, ca=None):
    """Return the status, media type and body. Redirects are not followed."""
    target = urlsplit(url)
    connection = HTTPSConnection(
        target.hostname,
        target.port,
        timeout=TIMEOUT,
        context=ssl.create_default_context(cafile=ca),
    )
    try:
        connection.request(method, target.path or "/", body)
        response = connection.getresponse()
        media_type = response.headers.get_content_type()
        content = response.read(MAX_BYTES)
        # Bytes are left if the body is too long or was cut off.
        if response.length or response.read(1):
            raise IncompleteRead(content)
        return response.status, media_type, content
    finally:
        connection.close()


def check_website():
    """Read the health endpoint, the home page and its scripts and styles."""
    site = os.environ["HEARTBEAT_SITE"]
    ca = os.environ.get("HEARTBEAT_CA") or None
    status, _, body = fetch(site + "/healthz", ca=ca)
    if status != 200 or json.loads(body) != {"status": "ok"}:
        return "health_failed"
    status, _, page = fetch(site, ca=ca)
    assets = set(ASSET.findall(page))
    if status != 200 or b'<div id="root"></div>' not in page:
        return "homepage_failed"
    if {kind for _, kind in assets} != ASSET_TYPES.keys():
        return "homepage_failed"
    for path, kind in sorted(assets):
        status, media_type, body = fetch(site + path.decode(), ca=ca)
        if status != 200 or media_type not in ASSET_TYPES[kind] or not body:
            return "asset_failed"
    if not _watch_certificates():
        return "ok"
    _host_source()
    from depositarai.operations.deployment import front_certificates

    return front_certificates.website_check(os.environ["EDGE_TLS_VM_DIR"])


def _watch_certificates():
    if not os.environ.get("EDGE_TLS_VM_DIR"):
        return False
    source = Path(__file__).resolve().parents[2] / "src"
    return (
        source / "depositarai/operations/deployment/front_certificates.py"
    ).is_file()


def _host_source():
    source = Path(__file__).resolve().parents[2] / "src"
    # A timer starts this file from any folder, without an install.
    sys.path.insert(0, str(source))  # noqa: TID251


def _refresh_status():
    _host_source()
    from depositarai.operations.deployment.refresh import (
        status as refresh_status,
    )

    return refresh_status


def check_refresh():
    """Read the result that the last scheduled refresh left on this host."""
    return _refresh_status().check()


def check_certificate():
    status = _refresh_status()
    code = status.check_certificate()
    if code in (status.TOKEN, status.TOKEN_MODE):
        return f"warning:{code}"
    return code


def check_disk():
    _host_source()
    from depositarai.operations.deployment import storage

    refresh = os.environ.get("REFRESH_ROOT")
    return storage.check(
        os.environ.get("HEARTBEAT_STORAGE", ""),
        volumes=storage.cache_volume(Path(refresh) if refresh else None),
    )


CHECKS = {
    "disk": check_disk,
    "refresh": check_refresh,
    "refresh-certificate": check_certificate,
    "website": check_website,
}
FAILURES = (
    AttributeError,
    HTTPException,
    ImportError,
    LookupError,
    OSError,
    RecursionError,
    StalledError,
    ValueError,
)


def ping_url():
    """Read the secret address from a file that only its owner can read."""
    path = Path(os.environ["HEARTBEAT_URL_FILE"])
    if path.stat().st_mode & 0o077:
        raise PermissionError
    url = path.read_text(encoding="utf-8").strip()
    if not PING_URL.fullmatch(url):
        raise ValueError
    return url


def attempt(action, seconds):
    """Name the error only: its message can hold the secret ping URL."""
    signal.alarm(seconds)
    try:
        return action()
    except FAILURES as error:
        return type(error).__name__
    finally:
        signal.alarm(0)


def _passed(code):
    return code == "ok" or code.startswith("warning:")


def report(code):
    """Send the result. Healthchecks answers OK only for a check it knows."""
    url, result = ping_url(), {"code": code}
    if sys.argv[1] == "website" and not _watch_certificates():
        result["tls"] = "not watched"
    if not _passed(code):
        url, result["help"] = url + "/fail", HELP
    status, _, reply = fetch(url, "POST", json.dumps(result))
    return "delivered" if (status, reply) == (200, b"OK") else "rejected"


def report_disk(code):
    """Give the first fault its own mail after a warning-only failure."""
    path = Path(os.environ["HEARTBEAT_URL_FILE"]).with_suffix(".warning")
    warning = code != "ok" and all(
        reason.endswith("_warning") for reason in code.split(",")
    )
    reset = "delivered"
    if not warning and code != "ok" and path.exists():
        # Try the fault even if Healthchecks didn't accept the reset. The
        # next check then tries the reset again.
        reset = attempt(lambda: report("ok"), TIMEOUT)
        signal.alarm(REPORT_SECONDS - TIMEOUT)
    delivery = report(code)
    if delivery == "delivered":
        if warning:
            path.touch(mode=0o600)
        elif reset == "delivered":
            path.unlink(missing_ok=True)
    return delivery


def main():
    """Exit with 0 only if the check passed and its report arrived."""
    (name,) = sys.argv[1:]
    signal.signal(signal.SIGALRM, stop)
    code = attempt(CHECKS[name], CHECK_SECONDS)
    send = report_disk if name == "disk" else report
    delivery = attempt(lambda: send(code), REPORT_SECONDS)
    print(json.dumps({"check": name, "code": code, "delivery": delivery}))
    return int(not _passed(code) or delivery != "delivered")


if __name__ == "__main__":
    raise SystemExit(main())
