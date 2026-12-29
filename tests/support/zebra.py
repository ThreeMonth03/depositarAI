"""Render a second site's public pages for the browser fixture."""

import json
import re
from pathlib import Path

from depositarai.operations.deployment import (
    front_proxy_config,
    gateway_config,
    page,
)
from depositarai.operations.deployment.public_entry.antibot import (
    render_challenge_assets,
)

TITLE = "Zebra Library"
ORIGIN = "https://library.example.org"


def pages():
    values = {
        "site": {
            "address": "https://catalog.example.org",
            "name": {"zh": "斑馬圖書館", "en": TITLE},
            "filter": "",
            "types": [],
            "fields": {},
        },
        "page": {"title": TITLE, "language": "en"},
        "operator": {"security": ORIGIN + "/report"},
    }
    first = page.read_page(values)
    gateway = {"active.conf": gateway_config.render_cluster_gateway("AB")}
    gateway_config.add_page(gateway, first)
    # Apply the first listener's literal substitutions to the built pages.
    rules = dict(
        re.findall(
            r"sub_filter '([^']+)' '([^']*)';", gateway["page-settings.conf"]
        )
    )
    rules["https://depositarai.test/"] = ORIGIN + "/"
    source = Path("web/dist")
    html = {}
    for path in ("index.html", "404.html", ".well-known/security.txt"):
        text = (source / path).read_text()
        pattern = re.compile("|".join(map(re.escape, rules)))
        html[path] = pattern.sub(lambda match: rules[match[0]], text)
    edge = render_challenge_assets(
        ORIGIN, dns_resolver="192.0.2.53", title=first["title"]
    )
    front = front_proxy_config.render_front_proxy(
        ORIGIN,
        "origin.example.org",
        "192.0.2.1",
        443,
        client_cidrs=["192.0.2.1/32"],
        title=first["title"],
    )
    for name, config in (
        ("entry", edge["antibot-nginx.conf"]),
        ("office", front.decode()),
    ):
        html[name] = re.findall(r"<!doctype html>.*?</html>", config, re.S)
    return html


if __name__ == "__main__":
    print(json.dumps(pages()))
