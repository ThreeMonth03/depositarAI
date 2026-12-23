"""Opt-in pinned OpenResty check of the challenge edge and guest identity.

One container without a network runs the rendered guest-only edge in front
of a stand-in gateway. The gateway executes each rendered route's real
boundary function and identity adapter with the real encrypted guest cookie;
a stand-in plays Anubis's verdict. No Redis, Anubis, website or GPU is used.
"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import pytest

from depositarai.operations.deployment.public_entry.profile import (
    validate_public_entry_config,
)
from depositarai.operations.image_recipes import APISIX_IMAGE
from depositarai.operations.shared.paths import repository_root
from tests.support.public_entry_compose import render_public_entry

pytestmark = pytest.mark.docker(job="private-website-oss-policy-runtime")

ROOT = repository_root()
SOURCE = "/source/tests/integration/public_entry"
LUA_PATH = (
    SOURCE + "/?.lua;/usr/local/apisix/deps/share/lua/5.1/?.lua;"
    "/usr/local/apisix/?.lua;;"
)
# The outer proxy on 8081 connects from 127.0.0.2, the only trusted proxy.
FIXTURE_SERVERS = (
    """
    lua_package_path "%s";
    init_by_lua_block { require("challenge_edge_fixture").init() }
    server {
        listen 127.0.0.1:8081;
        location / {
            proxy_bind 127.0.0.2;
            proxy_http_version 1.1;
            proxy_set_header Host $http_host;
            proxy_set_header X-Real-IP $http_x_test_client;
            proxy_set_header X-Test-Client '';
            proxy_pass http://127.0.0.1:8080;
        }
    }
    server {
        listen 127.0.0.1:8923;
        location = /.within.website/x/cmd/anubis/api/check {
            content_by_lua_block {
                require("challenge_edge_fixture").check()
            }
        }
    }
    server {
        listen 127.0.0.1:9080;
        # Like APISIX, accept the client address only from the edge.
        set_real_ip_from 127.0.0.1;
        location / {
            content_by_lua_block {
                require("challenge_edge_fixture").gateway()
            }
        }
    }
}
"""
    % LUA_PATH
)


def _replace(text, old, new):
    if text.count(old) != 1:
        raise AssertionError("rendered edge changed: " + old)
    return text.replace(old, new)


def _replace_in_location(text, name, old, new):
    start = text.index(f"        location {name} {{\n")
    finish = text.index("\n        }\n", start)
    location = _replace(text[start:finish], old, new)
    return text[:start] + location + text[finish:]


def render_plan(**settings):
    """Render a disposable, isolated public-entry profile."""
    with tempfile.TemporaryDirectory(prefix="depositar-edge-") as directory:
        root = Path(directory)
        (root / "state").mkdir(mode=0o700)
        raw = {
            "schema_version": 1,
            "state_root": str(root / "state"),
            "public_origin": "https://search.example.org",
            "access_mode": "anonymous",
            "antibot_enabled": True,
            "trusted_proxy_cidrs": ["127.0.0.2/32"],
            "network_subnets": {
                "website": "10.253.250.0/28",
                "quota": "10.253.250.16/28",
                "outbound": "10.253.250.32/28",
                "antibot-gateway": "10.253.250.48/28",
            },
        }
        for name in (
            "edge_secret_file",
            "redis_password_file",
            "guest_session_secret_file",
            "antibot_signing_key_file",
        ):
            path = root / name
            path.write_text("e" * 64 + "\n")
            path.chmod(0o600)
            raw[name] = str(path)
        raw.update(settings)
        return render_public_entry(validate_public_entry_config(raw))


def render_fixture():
    """Return the edge configuration and the rendered gateway routes."""
    plan = render_plan()
    edge = plan["assets"]["antibot-nginx.conf"]
    start = edge.index("    # Decision policy SHA-256")
    finish = edge.index("    server_tokens off;", start)
    edge = edge[:start] + "    access_log /dev/stdout abuse;\n" + edge[finish:]
    for location in ("/", "= /catalog.sqlite.gz"):
        edge = _replace_in_location(
            edge,
            location,
            "            if ($abuse_retry != 0) { return 418; }\n",
            "",
        )
    start = edge.index("        location @abuse_blocked {")
    finish = edge.index("        location @rate_limited {", start)
    edge = edge[:start] + edge[finish:]
    for old, new in (
        # OpenResty runs the APISIX Lua contracts in this fixture. The
        # pinned Nginx ingress fixture exercises the njs header guard.
        ("load_module /usr/lib/nginx/modules/ngx_http_js_module.so;\n", ""),
        (
            "    js_import entry from /etc/nginx/antibot-request.js;\n",
            "",
        ),
        ("    js_set $entry_invalid_headers entry.invalid;\n", ""),
        ("    js_set $entry_destination entry.destination;\n", ""),
        (
            "        location = /_defense_metrics {\n"
            "            internal;\n"
            "            js_periodic abuse.publishCounts interval=60s;\n"
            "        }\n",
            "",
        ),
        ("js_import abuse from /etc/nginx/abuse.js;\n", ""),
        ("js_shared_dict_zone zone=audit_keys:32k timeout=24h;\n", ""),
        (
            "js_set $audit_source abuse.source;\n",
            'map $request_id $audit_source { default ""; }\n',
        ),
        ("        if ($entry_invalid_headers = 1) { return 400; }\n", ""),
        ("    resolver 127.0.0.11 valid=10s ipv6=off;\n", ""),
        ("http://public-entry:9080", "http://127.0.0.1:9080"),
        ("http://antibot:8923", "http://127.0.0.1:8923"),
    ):
        edge = _replace(edge, old, new)
    # The pages and their files choose the next step in the same way.
    for location in ("/", "/assets/", "= /catalog.sqlite.gz"):
        edge = _replace_in_location(
            edge,
            location,
            'try_files "" $entry_destination;',
            'try_files "" $entry_route;',
        )
    edge = edge.replace(
        "/etc/nginx/antibot-errors.conf",
        "/source/deploy/config/public-entry/antibot/errors.conf",
    )
    if not edge.endswith("}\n"):
        raise AssertionError("rendered edge changed: http block")
    edge = (
        "env DEPOSITAR_EDGE_KEY;\n"
        "env DEPOSITAR_GUEST_SESSION_SECRET;\n"
        "env DEPOSITAR_TEST_ROUTES;\n" + edge[: -len("}\n")] + FIXTURE_SERVERS
    )
    routes = []
    for route in plan["apisix_routes"]["routes"]:
        plugins = route["plugins"]
        routes.append(
            {
                "uri": route["uri"],
                "methods": route["methods"],
                "functions": [
                    plugins[name]["functions"][0]
                    for name in (
                        "serverless-pre-function",
                        "serverless-post-function",
                    )
                    if name in plugins
                ],
            }
        )
    return edge, routes


class ChallengeEdgeRuntimeTests(unittest.TestCase):
    def test_guest_identity_needs_a_verified_pass_and_a_trusted_network(self):
        edge, routes = render_fixture()
        start = (
            'printf "%s" "$DEPOSITAR_TEST_EDGE_CONF" > /tmp/nginx.conf'
            " && /usr/local/openresty/nginx/sbin/nginx -p /tmp/ -e stderr"
            " -c /tmp/nginx.conf"
            " && exec /usr/local/openresty/bin/resty"
            " -I /usr/local/apisix/deps/share/lua/5.1 -I "
            + SOURCE
            + " "
            + SOURCE
            + "/challenge_edge_contract.lua"
        )
        result = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--pull",
                "never",
                "--runtime",
                "runc",
                "--network",
                "none",
                "--cpus",
                "0.5",
                "--memory",
                "256m",
                "--memory-swap",
                "256m",
                "--pids-limit",
                "32",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,nodev,size=16m",
                "--env",
                "NVIDIA_VISIBLE_DEVICES=void",
                "--env",
                "DEPOSITAR_EDGE_KEY=" + "d" * 64,
                "--env",
                "DEPOSITAR_GUEST_SESSION_SECRET=" + "b" * 64,
                "--env",
                "DEPOSITAR_TEST_EDGE_CONF=" + edge,
                "--env",
                "DEPOSITAR_TEST_ROUTES=" + json.dumps(routes),
                "--mount",
                f"type=bind,src={ROOT},dst=/source,readonly",
                "--entrypoint",
                "/bin/sh",
                APISIX_IMAGE,
                "-c",
                start,
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        self.assertIn("challenge edge contracts passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
