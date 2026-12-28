"""Operator-selected browser origins."""

from urllib.parse import SplitResult, urlsplit

NATIVE_PUBLIC_VERSION = "1"
NATIVE_PUBLIC_ROOT = "/_depositar_public/"
NATIVE_PUBLIC_PREFIX = NATIVE_PUBLIC_ROOT + "v" + NATIVE_PUBLIC_VERSION
NATIVE_PUBLIC_HEADER = "X-Depositar-Native-Public"
OPERATOR_PREFIX = "/_depositar_operator"
DATASET_FOLDER = "/dataset/"


def validate_origin(value: str, name: str = "origin") -> SplitResult:
    """Validate a fixed browser origin without granting any network access."""
    bare = ValueError(name + ": expected only https://host:port")
    if (
        not isinstance(value, str)
        or not value.isascii()
        or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)
        or "\\" in value
    ):
        raise bare
    try:
        parsed = urlsplit(value)
        # Accessing port also rejects malformed and out-of-range values.
        _ = parsed.port
    except ValueError:
        raise bare from None
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path
        or parsed.query
        or parsed.fragment
        or value != f"{parsed.scheme}://{parsed.netloc}"
    ):
        raise bare
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname == "127.0.0.1"
    ):
        raise ValueError(f"{name}: HTTP works only for 127.0.0.1, use https")
    return parsed
