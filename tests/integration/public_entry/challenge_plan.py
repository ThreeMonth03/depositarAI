"""Render the public entry for the Lua and observability checks."""

from unittest.mock import patch

from depositarai.operations.deployment import tls
from tests.support.public_entry_compose import (
    example_config,
    render_public_entry,
)


def render_plan(**settings):
    """Render an entry with the networks that the Lua contract names."""
    with patch.object(tls, "certificate_serial", return_value="AA"):
        return render_public_entry(
            example_config(
                network_subnets={
                    "website": "10.253.250.0/28",
                    "quota": "10.253.250.16/28",
                    "outbound": "10.253.250.32/28",
                    "antibot-gateway": "10.253.250.48/28",
                },
                **settings,
            )
        )
