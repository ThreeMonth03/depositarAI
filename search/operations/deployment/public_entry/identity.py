"""Render the adapter for challenge-bound guest identities."""

import hashlib
import json
from pathlib import Path

from .quota import TURN_RULES, rule_window


# An Anubis pass lasts this long. A guest identity in the anonymous mode is
# derived from one pass, so its cookie lasts as long as the pass can.
CHALLENGE_HOURS = 24


def identity_lua():
    return Path(__file__).with_suffix(".lua").read_text(encoding="utf-8")


def render_identity(config):
    """Render identity rules for the existing deployment profile."""
    return render_identity_policy(
        config,
        config.public_origin,
        (
            *config.trusted_proxy_cidrs,
            *(getattr(config, "network_subnets", None) or {}).values(),
        ),
    )


def render_identity_policy(quotas, public_origin, internal_networks):
    """Render challenge identity from explicit trusted infrastructure."""
    windows = {
        rule.capitalize(): rule_window(quotas, rule) for rule in TURN_RULES
    }
    windows["Session"] = quotas.session_window_seconds
    options = {
        "bucket": hashlib.sha256(public_origin.encode("ascii")).hexdigest(),
        "quota_per_guest": quotas.quota_per_guest,
        "windows": windows,
        "guest_lifetime_seconds": CHALLENGE_HOURS * 3600,
        # A request still coming from infrastructure lost its visitor address.
        "internal_networks": internal_networks,
    }
    encoded = json.dumps(
        json.dumps(options, sort_keys=True, separators=(",", ":"))
    )
    return (
        "return require('depositar_identity').handler("
        "require('cjson.safe').decode(" + encoded + "))"
    )
