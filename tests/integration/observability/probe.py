"""Ask a program of the monitoring over loopback until it answers.

The container test sends this file into the network of an image without a
shell, so it needs nothing but the standard library.
"""

import json
import sys
import time
from base64 import b64encode
from collections.abc import Callable
from http.client import HTTPConnection, HTTPException


def request(port: int, path: str, password: str = "") -> bytes:
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    login = b64encode(f"admin:{password}".encode()).decode()
    headers = {"Authorization": f"Basic {login}"} if password else {}
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"{path} returned {response.status}")
        return response.read()
    finally:
        connection.close()


def route(policy: dict) -> dict:
    """Compare routing and timing, ignoring fields Grafana adds on read."""
    fields = (
        "receiver",
        "group_by",
        "group_wait",
        "group_interval",
        "repeat_interval",
        "object_matchers",
    )
    return {
        **{key: policy.get(key) or None for key in fields},
        "routes": [route(child) for child in policy.get("routes") or []],
    }


def listed(data: dict) -> dict[str, list]:
    """Reduce the chart's files and Grafana's replies to the same form."""
    return {
        "rules": sorted([r["uid"], r["title"]] for r in data["rules"]),
        "contacts": sorted(
            [c["uid"], c["name"], c["type"]]
            for c in data["contacts"]
            if c["name"] != "grafana-default-email"
        ),
        "policies": [route(policy) for policy in data["policies"]],
        "dashboards": sorted(
            [d["uid"], d["title"]] for d in data["dashboards"]
        ),
    }


def check(get: Callable[[str], bytes], health: str, expected: dict) -> None:
    body = get(health)
    if not expected:
        return
    if json.loads(body)["database"] != "ok":
        raise RuntimeError("Grafana database unavailable")
    prefix = "/api/v1/provisioning/"
    actual = listed(
        {
            "rules": json.loads(get(prefix + "alert-rules")),
            "contacts": json.loads(get(prefix + "contact-points")),
            "policies": [json.loads(get(prefix + "policies"))],
            "dashboards": json.loads(
                get("/api/search?type=dash-db&limit=5000")
            ),
        }
    )
    for kind, entries in expected.items():
        if actual[kind] != entries:
            raise RuntimeError(
                f"{kind} expected {entries!r}, got {actual[kind]!r}"
            )


def main() -> None:
    port, health, password, expected = json.load(sys.stdin)
    deadline = time.monotonic() + 90
    while True:
        try:
            check(lambda path: request(port, path, password), health, expected)
        except (OSError, HTTPException, RuntimeError) as error:
            if time.monotonic() >= deadline:
                raise SystemExit(str(error)) from error
            time.sleep(0.5)
        else:
            return


if __name__ == "__main__":
    main()
