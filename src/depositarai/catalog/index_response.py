"""Validate OpenSearch replies shared by catalog writes and searches."""

from collections.abc import Mapping
from typing import Any


def complete_shards(value: Mapping[str, Any]):
    shards = value.get("_shards", {})
    return (
        type(shards) is dict
        and type(shards.get("total")) is int
        and shards["total"] >= 1
        and type(shards.get("successful")) is int
        and shards["successful"] == shards["total"]
        and type(shards.get("failed")) is int
        and shards["failed"] == 0
    )
