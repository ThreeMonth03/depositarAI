"""Compare what the servers on the way of a request have to agree on."""

import math
import re
import unittest
from functools import cache
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import get_args
from unittest.mock import patch

from depositarai.api.conversation.context import TURN_DEADLINE_S
from depositarai.api.conversation.overview.reply import OVERVIEW_DEADLINE_S
from depositarai.api.shared import readiness
from depositarai.api.shared.admission import SEARCH_WAIT_SECONDS
from depositarai.operations.deployment import (
    entry_settings,
    office_proxy_config,
    proxy_tls_config,
    tls,
)
from depositarai.operations.deployment.refresh import (
    cluster as refresh_cluster,
)
from depositarai.operations.deployment.refresh import run as refresh
from depositarai.operations.shared.paths import repository_root
from depositarai.website_backend.app import OVERVIEW_WAIT_SECONDS
from depositarai.website_backend.public_models import ErrorCode
from depositarai.website_backend.redis_sessions import TURN_LEASE_SECONDS
from depositarai.website_backend.upstream import (
    OVERVIEW_TIMEOUT,
    READ_MARGIN_SECONDS,
    TURN_TIMEOUT,
)

ROOT = repository_root()
ORIGIN = "https://office.example.test"
PROXY_READ = r'(?:proxy_read_timeout |"read": )(\d+)'
CATALOG_SEND = (
    r"(?:location (?:= /catalog\.sqlite\.gz|@catalog) \{"
    r'|"http_server_location_configuration_snippet": ")'
    r"(?s:.*?)(?<!_)send_timeout (\d+)s;"
)


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def values(pattern, text):
    found = [int(value) for value in re.findall(pattern, text)]
    assert found, pattern
    return found


@cache
def servers():
    """Render the servers of the site, from the website outwards."""
    policy = entry_settings.K3sEntryPolicy(ORIGIN, Path("/tls"))
    with patch.object(tls, "certificate_serial", return_value="AA"):
        assets = entry_settings.render(
            policy,
            dns_service_ip="203.0.113.53",
            internal_cidrs=["203.0.113.0/25"],
            office_peer="192.0.2.7",
            client_fingerprints=["a" * 64],
        )
    vm = office_proxy_config.render_vm(
        ORIGIN,
        "origin.example.test",
        "192.0.2.7",
        proxy_tls_config.PORT,
        client_cidrs=("192.0.2.0/24",),
    )
    entry = assets["entrySettings"]
    return {
        # The website's own nginx, with what its public listener includes.
        "website": assets["gatewaySettings"]["active.conf"]
        + read("deploy/config/web-nginx/public-website.conf")
        + read("deploy/config/web-nginx/website-server.conf")
        + read("deploy/config/web-nginx/website-static.conf"),
        "routes": entry["apisix.yaml"],
        "gateway": entry["config.yaml"],
        "entry": entry["antibot-nginx.conf"],
        "origin": assets["officeOriginSettings"]["nginx.conf"],
        "office": vm.decode(),
    }


class TimeoutTests(unittest.TestCase):
    """A server waits longer than the one behind it.

    Otherwise it gives up first, and the visitor gets its general error
    instead of the reply that knows the reason.
    """

    def assert_ordered(self, *limits):
        """Each limit is shorter than the next one."""
        self.assertEqual(limits, tuple(sorted(set(limits))))

    def test_a_turn(self):
        waits = {
            name: values(PROXY_READ, text) for name, text in servers().items()
        }
        for inner, outer in pairwise(waits.values()):
            self.assertLessEqual(max(inner), min(outer))
        browser = values(
            r"REQUEST_TIMEOUT_MS = (\d+)_000", read("web/src/api/http.ts")
        )
        self.assert_ordered(
            SEARCH_WAIT_SECONDS,
            TURN_DEADLINE_S,
            TURN_TIMEOUT - READ_MARGIN_SECONDS,
            TURN_TIMEOUT,
            min(waits["website"]),
        )
        # The office only passes on what the entry answers in time.
        entry = max(waits["entry"])
        self.assert_ordered(entry, *browser, TURN_LEASE_SECONDS)
        self.assertLessEqual(
            entry,
            *values(r"worker_shutdown_timeout (\d+)s;", servers()["website"]),
        )

    def test_an_overview(self):
        browser = values(
            r'"/api/overview",[^}]+},[^}]+?(\d+)_000,',
            read("web/src/search/overview.ts"),
        )
        self.assert_ordered(
            OVERVIEW_DEADLINE_S,
            OVERVIEW_TIMEOUT - READ_MARGIN_SECONDS,
            OVERVIEW_TIMEOUT,
            OVERVIEW_WAIT_SECONDS + OVERVIEW_TIMEOUT,
            *browser,
            min(values(PROXY_READ, servers()["website"])),
        )

    def test_readiness(self):
        cluster = SimpleNamespace(key="fixture", deadline=math.inf)
        with (
            patch.object(refresh_cluster, "UrllibTransport") as transport,
            self.assertRaises(TimeoutError),
        ):
            send = transport.return_value.send
            send.side_effect = TimeoutError
            refresh.Cluster.api_get(cluster, "192.0.2.7", "/readyz")
        self.assertLess(
            readiness.WAIT_SECONDS + readiness.BACKEND_SECONDS,
            send.call_args.kwargs["timeout"],
        )

    def test_a_download(self):
        """A slow visitor blocks each server in turn, the outermost first."""
        sends = [
            values(CATALOG_SEND, text)
            for name, text in servers().items()
            if name != "routes"
        ]
        for inner, outer in pairwise(sends):
            self.assertGreaterEqual(min(inner), max(outer))


class ErrorCodeTests(unittest.TestCase):
    def test_the_page_lists_each_code_of_the_servers_before_the_website(self):
        quota = read(
            "src/depositarai/operations/deployment/public_entry/"
            "quota_response.lua"
        )
        codes = {
            *re.findall(r'"code": ?"(\w+)"', "".join(servers().values())),
            *re.findall(r'"(\w+_quota_exceeded)"', quota),
            # The gateway sends this instead of pool_quota_exceeded after
            # 2027-03-31. Pages must know it before that.
            "network_quota_exceeded",
        }
        page = re.findall(r'\n  \| "(\w+)"', read("web/src/api/errors.ts"))
        self.assertEqual(codes - set(get_args(ErrorCode)), set(page))
