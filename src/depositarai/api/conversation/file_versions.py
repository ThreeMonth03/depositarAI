"""Read the date and the version that a publisher put into a file name."""

import re
import unicodedata
from datetime import date

from depositarai.catalog.search_terms import catalog_comparison_key

_DATE = re.compile(
    r"(?<!\d)(?P<year>(?:19|20)\d{2})"
    r"(?P<sep>[-_./年])?(?P<month>0?[1-9]|1[0-2])"
    r"(?:(?(sep)[-_./月])(?P<day>0[1-9]|[12]\d|3[01])日?)?"
    r"(?!\d|[-_./月]\d{1,2}(?!\d))",
    re.I,
)
_TAG = re.compile(
    r"(?<![a-z0-9])(?:v(?:er(?:sion)?)?|rev(?:ision)?|release)[-_ .]*"
    r"(?P<tag>\d{1,3}(?:\.\d{1,4}){0,3}[a-z]?)(?![a-z0-9])",
    re.I,
)


def _valid_date(match: re.Match[str]):
    year, month, day = (
        int(match[key] or 1) for key in ("year", "month", "day")
    )
    try:
        value = date(year, month, day).isoformat()
    except ValueError:
        return None
    return value if match["day"] else value[:7]


def filename_version(name: str, legacy_date: str | None = None):
    """Read filename labels separately from resource timestamps."""
    normalized = unicodedata.normalize("NFKC", name)
    dates = {
        value for m in _DATE.finditer(normalized) if (value := _valid_date(m))
    }
    tag = _TAG.search(normalized)
    version = next(iter(dates)) if len(dates) == 1 else None
    if not dates:
        version = legacy_date
    family = catalog_comparison_key(_TAG.sub("", _DATE.sub("", normalized)))
    return version, tag["tag"] if tag else None, family
