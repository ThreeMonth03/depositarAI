"""Match years in file names to a requested period."""

import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple
from urllib.parse import unquote, urlsplit

from depositarai.catalog.coverage import filename_periods, filename_years
from depositarai.catalog.formats import decode_upload, file_urls
from depositarai.conditions.predicates import (
    queried_file_years,
    query_years,
)

from .card_fields import (
    DISPLAY_STRING_LIMITS,
    MAX_FILENAME_YEAR,
    MIN_FILENAME_YEAR,
)


def _names_period(
    file: Mapping[str, Any],
    modified: str | None,
    interval: tuple[int, int] | None,
):
    # A preview's URL is a landing page ending in a UUID, not a filename.
    return bool(interval) and file_matches_period(
        {"name": file["name"]}, modified, interval
    )


def period_links(
    contexts: Sequence[Mapping[str, Any]],
    modified: str | None,
    interval: tuple[int, int],
):
    """Link the previews of the requested years, which a page shows first.

    The previews themselves stay in the order of their IDs. A page that was
    opened before a release refuses any other order.
    """
    return [
        {field: file[field] for field in ("name", "format", "url")}
        for file in contexts
        if _names_period(file, modified, interval)
    ]


def _basename(url: str, uploads: set[str]):
    try:
        path = urlsplit(url).path
    except ValueError:
        return ""
    segment = path.rsplit("/", 1)[-1]
    return decode_upload(segment) if segment in uploads else unquote(segment)


def _filenames(
    resources: Sequence[Mapping[str, Any]], urls: Sequence[str] = ()
):
    names = (
        name
        for resource in resources
        for name in (resource["name"], resource.get("file_name"))
        if isinstance(name, str)
        and 0 < len(name) <= DISPLAY_STRING_LIMITS["resource_name"]
    )
    uploads = {resource.get("upload_segment", "") for resource in resources}
    basenames = (_basename(url, uploads) for url in urls)
    return [
        unicodedata.normalize("NFKC", name)
        for name in (*names, *basenames)
        if name
    ]


# Without a modification date, allow the full range the card can show.
# The catalog allows one year after the modification year.
_FALLBACK_YEAR = str(MAX_FILENAME_YEAR - 1)


def _filename_years(
    names: list[str], modified: str | None, label_years: Sequence[int]
):
    # The card lists only named years, even for a range.
    years = set(label_years) | {
        year
        for span in filename_periods(names, modified or _FALLBACK_YEAR)
        for year in span
    }
    return sorted(year for year in years if year <= MAX_FILENAME_YEAR)


def file_matches_period(
    file: Mapping[str, Any],
    modified: str | None,
    interval: tuple[int, int] | None,
):
    """Break ties by overlap with a file's named years, never by its age."""
    if not interval:
        return False
    first, last = query_years(*interval)
    names = _filenames([file], file_urls(file))
    if any(first <= y <= last for y in filename_years(names, modified)):
        return True
    return any(
        start <= last and first <= min(end, MAX_FILENAME_YEAR)
        for start, end in filename_periods(names, modified or _FALLBACK_YEAR)
    )


class CardTime(NamedTuple):
    interval: tuple[int, int] | None
    outside_coverage: Sequence[int]
    # The years in file labels by the rule of the catalog, as the filter
    # counts them.
    label_years: Sequence[int] = ()


def card_time(
    projected: Mapping[str, Any],
    interval: tuple[int, int] | None,
    label_years: Sequence[int],
):
    if interval is None:
        return CardTime(None, [], label_years)
    outside = [
        year
        for year in queried_file_years(projected, interval)
        if MIN_FILENAME_YEAR <= year <= MAX_FILENAME_YEAR
    ]
    return CardTime(interval, outside, label_years)
