"""Normalize file links and edition labels for catalog cards."""

import unicodedata

from .resources import MAX_URL_CHARS


def file_urls(resource):
    """Read actual file URLs, excluding a generated resource landing page."""
    return tuple(
        stripped
        for url in (resource.get("url"), *resource.get("alternate_urls", ()))
        if isinstance(url, str)
        and len(url) <= MAX_URL_CHARS
        and (stripped := url.strip())
    )


def edition_labels(values):
    return sorted(
        {
            unicodedata.normalize("NFKC", str(value)).casefold().strip()
            for value in values
            if type(value) in (str, int) and str(value).strip()
        }
    )
