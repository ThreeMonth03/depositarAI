"""Render the small trusted-principal adapter; OIDC and crypto stay
upstream.
"""

import hashlib
import json
from pathlib import Path

from .quota import TURN_RULES, rule_window


# An Anubis pass lasts this long. A guest identity in the anonymous mode is
# derived from one pass, so its cookie lasts as long as the pass can.
CHALLENGE_HOURS = 24


def identity_lua():
    return Path(__file__).with_suffix(".lua").read_text(encoding="utf-8")


def render_identity(config, *, redirect=False):
    anonymous = config.access_mode == "anonymous"
    windows = {
        rule.capitalize(): rule_window(config, rule)
        for rule in TURN_RULES[config.access_mode]
    }
    windows["Session"] = config.session_window_seconds
    options = {
        "access_mode": config.access_mode,
        "bucket": hashlib.sha256(
            config.public_origin.encode("ascii")
        ).hexdigest(),
        "quota_per_guest": config.quota_per_guest,
        "windows": windows,
        "guest_lifetime_seconds": CHALLENGE_HOURS * 3600
        if anonymous
        else windows["Individual"],
        "redirect": redirect,
    }
    if anonymous:
        # Never a visitor: the proxies in front and the entrance's own
        # networks. A request still from one lost its client address.
        options["internal_networks"] = [
            *config.trusted_proxy_cidrs,
            *(getattr(config, "network_subnets", None) or {}).values(),
        ]
    else:
        options.update(
            issuer=config.oidc_issuer,
            client_id=config.oidc_client_id,
            quota_per_account=config.quota_per_account,
            quota_guest_pool=config.quota_guest_pool,
            quota_user_pool=config.quota_user_pool,
        )
    encoded = json.dumps(
        json.dumps(options, sort_keys=True, separators=(",", ":"))
    )
    return (
        "return require('depositar_identity').handler("
        "require('cjson.safe').decode(" + encoded + "))"
    )
