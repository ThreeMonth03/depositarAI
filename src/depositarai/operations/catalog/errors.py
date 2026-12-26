"""Errors that a catalog build may report."""


class CatalogBuildError(ValueError):
    """A check of the new catalog failed."""


class BulkWriteError(CatalogBuildError):
    """A rejected batch with bounded details for the private run report."""

    def __init__(self, failures: list[dict[str, str | int]]):
        super().__init__("catalog_direct_bulk_response_invalid")
        self.failures = failures
