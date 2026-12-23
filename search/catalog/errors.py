"""Credential-free errors shared by sealed catalog readers."""


class CatalogError(RuntimeError):
    """Base error whose messages contain no remote response data."""


class ProtocolError(CatalogError):
    pass


class BundleError(CatalogError):
    pass


class UnsafeQueryError(CatalogError):
    pass
