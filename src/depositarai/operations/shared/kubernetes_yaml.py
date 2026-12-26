"""Read what Helm renders."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import yaml

try:
    # The parser in C is many times faster. PyYAML's packages contain it.
    from yaml import CSafeLoader as Loader
except ImportError:
    from yaml import SafeLoader as Loader


def objects(manifest: str | bytes) -> Iterator[dict[str, Any]]:
    """Give each object of a manifest. A document can be empty."""
    for document in yaml.load_all(manifest, Loader):
        if document:
            yield document
