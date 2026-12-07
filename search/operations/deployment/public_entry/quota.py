"""Render native APISIX counters and the busy-turn refund that undoes them;
the adapter supplies validated request variables.
"""

from pathlib import Path


# The refund connects as the same restricted Redis user as limit-count.
REDIS = {
    "redis_host": "quota-redis",
    "redis_port": 6379,
    "redis_username": "gateway",
    "redis_timeout": 1000,
}
# Keep rule order and Redis key shapes stable for existing visitor counters.
TURN_RULES = ("individual", "network", "global")


def lua_source(name):
    return Path(__file__).with_name(name).read_text(encoding="utf-8")


def rule_window(config, rule):
    """Return the window in seconds of one turn rule.

    :param rule: a name from ``TURN_RULES``; a rule without its own window
        uses ``quota_window_seconds``.
    """
    own = getattr(config, "quota_" + rule + "_window_seconds", None)
    return config.quota_window_seconds if own is None else own


def _turn_rule(config, rule, suffix):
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


def render_counter(config, *, session=False):
    suffix = "$http_x_depositar_quota_bucket"
    if session:
        window = "$http_x_depositar_session_ttl"
        period = "$http_x_depositar_session_period"
        scopes = [
            (
                "Individual",
                config.session_limit,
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


def render_refund(config, *, session=False):
    """Name every counter of the route, in rule order, for a proven refund.

    The website proves a turn the API never admitted, or a session it had
    no room to create.
    """
    rules = render_counter(config, session=session)["rules"]
    return {"counters": [rule["key"] for rule in rules], **REDIS}
