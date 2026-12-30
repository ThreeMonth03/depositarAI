"""An empty catalog for the tests of a search that don't bring one."""

from contextlib import contextmanager
from unittest.mock import patch

import pytest

from depositarai.api.conversation import catalog_records, references
from depositarai.api.shared.catalog import CatalogLookups
from depositarai.catalog.bundle import CatalogBundle
from depositarai.catalog.errors import BundleError


def _or_empty(module, name, empty):
    read = getattr(module, name)

    def read_or_empty(settings):
        try:
            return read(settings)
        except (BundleError, OSError):
            return empty

    return patch.object(module, name, read_or_empty)


@contextmanager
def readable_catalog():
    """Know no dataset, because a search ends if it can't read the catalog."""
    bundle = CatalogBundle("a" * 64, "b" * 64, (), {}, {})
    with (
        _or_empty(catalog_records, "sealed_bundle", bundle),
        _or_empty(references, "lookups", CatalogLookups({}, {})),
    ):
        yield


@pytest.fixture(autouse=True)
def empty_catalog():
    with readable_catalog():
        yield
