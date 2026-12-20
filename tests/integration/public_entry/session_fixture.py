"""Pace test traffic and attribute session failures in disposable proxies."""

import json
import subprocess

_FAILURE_LOG = """
    map "$request_method $uri $status" $fixture_session_failed {
        default 0;
        "POST /api/session 503" 1;
    }
    log_format fixture_session escape=json
        '{"event":"fixture_session_503","request_id":"$audit_id",'
        '"upstream":"$upstream_status",'
"""
_ACCESS_LOG = (
    "access_log /dev/stdout fixture_session if=$fixture_session_failed;"
)


def _replace_directive(config, old, new):
    if config.count(old) != 1:
        raise AssertionError(f"fixture expected one occurrence of {old!r}")
    return config.replace(old, new)


def configure_session_fixture(root, *, paced):
    edge = root / "antibot-nginx.conf"
    config = edge.read_text()
    if paced:
        # Let the same 2 r/s limiter release each POST when it has capacity.
        # Retain its burst and rejection status, and all downstream limits.
        config = _replace_directive(
            config,
            "limit_req zone=expensive_ip burst=6 nodelay;",
            "limit_req zone=expensive_ip burst=6;",
        )
    edge.write_text(
        _replace_directive(
            config,
            "    access_log /dev/stdout abuse_sampled",
            _FAILURE_LOG
            + """        '"anubis":"$entry_challenge_status",'
        '"rate":"$limit_req_status",'
        '"connections":"$limit_conn_status","blocked":"$abuse_rejected"}';
    """
            + _ACCESS_LOG
            + "\n    access_log /dev/stdout abuse_sampled",
        )
    )
    gateway = root / "config.yaml"
    config = json.loads(gateway.read_text())
    nginx = config["nginx_config"]
    nginx["http_configuration_snippet"] += (
        _FAILURE_LOG + """        '"limiter":"$fixture_limiter"}';\n"""
    )
    nginx["http_server_configuration_snippet"] += (
        'set $fixture_limiter "";\n' + _ACCESS_LOG + "\n"
    )
    gateway.write_text(json.dumps(config))
    plugin = root / "depositar-abuse.lua"
    plugin.write_text(
        _replace_directive(
            plugin.read_text(),
            "if status == 500 then\n",
            "if status == 500 then\n"
            "                ngx.var.fixture_limiter ="
            ' plugin.name .. ":error"\n',
        )
    )


def _last_failure(compose, service, request_id=None):
    try:
        lines = compose(
            "logs",
            "--no-log-prefix",
            "--no-color",
            "--tail",
            "100",
            service,
            timeout=10,
        ).stdout.splitlines()
    except (AssertionError, subprocess.TimeoutExpired):
        return {}
    for line in reversed(lines):
        if line.startswith('{"event":"fixture_session_503",'):
            row = json.loads(line)
            if request_id is None or row["request_id"] == request_id:
                return row
    return {}


def session_failure(compose):
    # Probes in this fixture are sequential. The edge emits a record for
    # every failed POST, even when the ordinary access log is sampled.
    edge = _last_failure(compose, "public-edge")
    if not edge:
        return {"component": "unknown", "limiter": "evidence_unavailable"}
    gateway = _last_failure(compose, "public-entry", edge["request_id"])
    if edge["anubis"].startswith("5"):
        component = "anubis"
    elif gateway.get("upstream") == "503":
        component = "backend"
    elif gateway or edge["upstream"] == "503":
        component = "gateway"
    else:
        component = "public-edge"
    # The staged log formats contain only statuses, state and a synthetic
    # request ID. They never select a cookie, token, request body or URL.
    return {
        "component": component,
        "request_id": edge["request_id"],
        "limiter": gateway.get("limiter") or "no_gateway_limiter_error",
        "anubis_status": edge["anubis"],
        "edge_upstream_status": edge["upstream"],
        "gateway_upstream_status": gateway.get("upstream"),
        "edge_rate": edge["rate"],
        "edge_connections": edge["connections"],
        "edge_blocked": edge["blocked"],
    }
