"""Public-entry configuration tests for publishing reservations."""

from pathlib import Path

import pytest

from search.operations.deployment.public_entry.profile import (
    PublicEntryConfig,
    PublicEntryError,
)

pytestmark = pytest.mark.integration


def test_publishing_subnet_requires_configured_networks():
    config = PublicEntryConfig(
        schema_version=1,
        state_root=Path("state"),
        public_origin="https://public.example.test",
        edge_secret_file=Path("edge-key"),
        redis_password_file=Path("redis-password"),
    )

    with pytest.raises(
        PublicEntryError, match="^public_entry_network_subnets_required$"
    ):
        config.publishing_subnet()
