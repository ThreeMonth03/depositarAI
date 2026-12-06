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
# Turn rules in counting order. The guest-only mode has no pool: every
# request is a guest, so a guest pool would only repeat the global rule.
TURN_RULES = {
    "anonymous": ("individual", "network", "global"),
    "mixed": ("individual", "pool", "global"),
    "login_required": ("individual", "global"),
}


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
            getattr(config, "quota_per_network", None),
            "$http_x_depositar_client_network",
        ),
        "pool": (
            "$http_x_depositar_quota_pool_limit",
            "$http_x_depositar_principal_kind",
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
        rules = [
            {
                "count": config.session_limit,
                "time_window": window,
                "key": (
                    "individual:$http_x_depositar_principal_kind:"
                    "$http_x_depositar_subject:"
                )
                + f"{suffix}:{period}",
                "header_prefix": "Individual",
            },
            {
                "count": 100,
                "time_window": window,
                "key": f"global:{suffix}:{period}",
                "header_prefix": "Global",
            },
        ]
    else:
        rules = [
            _turn_rule(config, rule, suffix)
            for rule in TURN_RULES[config.access_mode]
        ]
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
        # One common turn route gives both tiers one native global namespace.
        # Rules count attempted admissions sequentially; they are not a
        # transaction.
        "rules": rules,
        "_meta": {"error_response": {"error": {"code": "quota_exceeded"}}},
    }


def render_refund(config):
    """Name every turn counter, in rule order, for a proven busy refund."""
    return {
        "counters": [rule["key"] for rule in render_counter(config)["rules"]],
        **REDIS,
    }
