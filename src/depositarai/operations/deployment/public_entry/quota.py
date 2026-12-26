"""Render native APISIX counters and the refund that undoes them;
the adapter supplies validated request variables.
"""

import json
from collections.abc import Mapping
from pathlib import Path

from .policy import MODE_OPEN_FILE, EntryQuotas

# The refund connects as the same restricted Redis user as limit-count.
REDIS = {
    "redis_host": "quota-redis",
    "redis_port": 6379,
    "redis_username": "gateway",
    "redis_timeout": 1000,
}
# Keep rule order and Redis key shapes stable for existing visitor counters.
TURN_RULES = {
    "individual": "quota_per_guest",
    "network": "quota_per_network",
    "global": "quota_global",
}
TURN_CEILINGS = tuple(TURN_RULES.values())
WINDOWS = {
    "quota_per_guest": "quota_guest_window_seconds",
    "quota_per_network": "quota_network_window_seconds",
    "quota_global": "quota_global_window_seconds",
}
SESSION_CEILINGS = (
    "session_per_guest",
    "session_per_network",
    "session_global",
)
CEILINGS = (*TURN_CEILINGS, *SESSION_CEILINGS)


def lua_source(name: str):
    return Path(__file__).with_name(name).read_text(encoding="utf-8")


def rule_window(config: EntryQuotas, rule: str):
    """Return the window in seconds of one turn rule.

    :param rule: a name from ``TURN_RULES``; a rule without its own window
        uses ``quota_window_seconds``.
    """
    own = getattr(config, WINDOWS[TURN_RULES[rule]])
    return config.quota_window_seconds if own is None else own


def _turn_rule(config: EntryQuotas, rule: str, suffix: str):
    period = f"$http_x_depositar_{rule}_period"
    count, scope = {
        "individual": (
            "$http_x_depositar_turn_limit",
            "$http_x_depositar_principal_kind:$http_x_depositar_subject",
        ),
        "network": (
            config.quota_per_network,
            # An HMAC of the network: Redis persists counter keys.
            "$http_x_depositar_network_key",
        ),
        "global": (config.quota_global, None),
    }[rule]
    return {
        "count": count,
        # Its own epoch-aligned window: TTL ends at the next boundary.
        "time_window": f"$http_x_depositar_{rule}_ttl",
        "key": ":".join(
            part for part in (rule, scope, suffix, period) if part is not None
        ),
        "header_prefix": rule.capitalize(),
    }


def render_counter(config: EntryQuotas, *, session: bool = False):
    suffix = "$http_x_depositar_quota_bucket"
    if session:
        window = "$http_x_depositar_session_ttl"
        period = "$http_x_depositar_session_period"
        scopes = [
            (
                "Individual",
                config.session_per_guest,
                "individual:$http_x_depositar_principal_kind:"
                "$http_x_depositar_subject:",
            ),
            (
                "Network",
                config.session_per_network,
                "network:$http_x_depositar_network_key:",
            ),
            ("Global", config.session_global, "global:"),
        ]
        rules = [
            {
                "count": count,
                "time_window": window,
                "key": f"{scope}{suffix}:{period}",
                "header_prefix": prefix,
            }
            for prefix, count, scope in scopes
        ]
    else:
        rules = [_turn_rule(config, rule, suffix) for rule in TURN_RULES]
    return {
        "policy": "redis",
        **REDIS,
        "redis_password": "$ENV://DEPOSITAR_REDIS_PASSWORD",
        "redis_database": 0,
        "allow_degradation": False,
        "sync_interval": -1,
        "window_type": "fixed",
        "rejected_code": 429,
        "rejected_msg": "quota_exceeded",
        "show_limit_quota_header": True,
        # Rules count attempted admissions sequentially; they are not a
        # transaction.
        "rules": rules,
        "_meta": {"error_response": {"error": {"code": "quota_exceeded"}}},
    }


def render_refund(config: EntryQuotas, *, session: bool = False):
    """Name every counter of the route, in rule order.

    A shared refusal releases only earlier rules. The website can prove
    that a turn never started or that it had no room for a session.
    """
    rules = render_counter(config, session=session)["rules"]
    return {"counters": [rule["key"] for rule in rules], **REDIS}


def render_quota_selection(
    tightened: Mapping[str, int], *, session: bool = False, turn: bool = False
):
    """Select ceilings in the request chain after APISIX resolves secrets."""
    ceilings = SESSION_CEILINGS if session else TURN_CEILINGS
    counts = ", ".join(str(tightened[name]) for name in ceilings)
    lines = [
        "local core = require('apisix.core')",
        "local plugin = require('apisix.plugin')",
        "return function(_, ctx)",
        f" local selection = io.open({json.dumps(MODE_OPEN_FILE)}, 'r')",
        " local normal = selection and selection:read(10) == 'normal'",
        " if selection then selection:close() end",
        " if normal then return end",
    ]
    if not session:
        lines.append(
            " core.request.set_header(ctx, 'X-Depositar-Turn-Limit', "
            f"'{tightened['quota_per_guest']}')"
        )
    if turn or session:
        lines.extend(
            [
                f" local counts = {{{counts}}}",
                " local plugins = ctx.plugins",
                " for index = 1, #plugins, 2 do",
                "  if plugins[index].name == 'limit-count' then",
                "   local legacy = plugins[index + 1]",
                # APISIX 3.19 uses the resolved config's version in Redis
                # keys. Calculate it before modifying the request-local copy.
                "   local version = plugin.conf_version(legacy)",
                "   local selected = core.table.deepcopy(legacy)",
                "   selected._version = version",
                "   selected._meta = legacy._meta",
                "   for i, count in ipairs(counts) do",
                "    selected.rules[i].count = count",
                "   end",
                "   plugins[index + 1] = selected",
                "   return",
                "  end",
                " end",
                " return 500",
            ]
        )
    return "\n".join([*lines, "end"])
