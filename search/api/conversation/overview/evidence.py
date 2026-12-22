"""Select overview datasets and index the facts their metadata supports."""

from typing import NamedTuple

from search.catalog.bundle import file_years
from search.eligibility import EligibilityError

from ...shared.catalog import withdrawals
from .publisher_text import (
    clean_publisher_label,
    clean_publisher_text,
    without_contacts,
)
from .sentences import (
    _ADDRESSED,
    _CLAUSE,
    _FILE_WORD,
    _RECORD_TOTAL,
    _SEGMENT,
    _calendar_points,
    _date_ranges,
    _date_span,
    _DateSpan,
    _fold,
    _label_format,
    _letter_units,
    _normalized,
    _numbers,
    _record_value,
    _stem,
)

MAX_FILE_YEARS = 12


def _require_eligible(dataset_ids, settings):
    if not withdrawals(settings).ids.isdisjoint(dataset_ids):
        raise EligibilityError("overview dataset is withdrawn")


def _select_datasets(dataset_ids, bundle, settings):
    documents = {
        document["dataset_id"]: document for document in bundle.documents
    }
    if not set(dataset_ids) <= documents.keys():
        raise ValueError("overview dataset is not in the sealed catalog")
    _require_eligible(dataset_ids, settings)
    catalog_conditions = [
        bundle.condition_metadata[dataset_id] for dataset_id in dataset_ids
    ]
    datasets = [
        dataset_input(
            number,
            documents[dataset_id],
            conditions,
        )
        for number, (dataset_id, conditions) in enumerate(
            zip(dataset_ids, catalog_conditions, strict=True), 1
        )
    ]
    return datasets, catalog_conditions


def dataset_input(number, document, conditions):
    """Project one sealed catalog document and its condition metadata into
    bounded model input."""
    temporal = conditions["temporal"]
    return {
        "number": number,
        "title": document["title"],
        "organization": clean_publisher_label(document["organization_title"]),
        "description": clean_publisher_text(document["notes"], 600),
        "coverage": {"start": temporal["start"], "end": temporal["end"]},
        "file_years": list(conditions["file_years"])[:MAX_FILE_YEARS],
        "formats": [
            clean_publisher_label(label)
            for label in document["resource_formats"][:12]
        ],
        "tags": [clean_publisher_label(tag) for tag in document["tags"][:12]],
        "resources": [
            {
                "name": clean_publisher_label(resource["name"], 120),
                "format": resource["format"],
                "columns": [
                    clean_publisher_label(column)
                    for column in resource["columns"][:16]
                ],
                "excerpt": clean_publisher_text(resource["excerpt"], 200),
            }
            for resource in document["resource_context"][:3]
        ],
    }


def _model_dataset(item):
    # The hint draws attention to a conflict without adding evidence to
    # the checker or inferring a bound that the catalog does not record.
    start, end = item["coverage"]["start"], item["coverage"]["end"]
    span = _date_span(start or end, end or start)
    outside = []
    if span is not None:
        first, last = (endpoint[0] for endpoint in span)
        outside = [
            year
            for year in item["file_years"]
            if (start and year < first) or (end and year > last)
        ]
    return {
        **_model_evidence(item),
        "file_years_outside_coverage": outside,
    }


def _model_evidence(item):
    # Keep the original title for the metadata fallback safety checks.
    return {**item, "title": without_contacts(item.get("title", ""))}


def _index_datasets(datasets, catalog_conditions):
    conditions = (
        [None] * len(datasets)
        if catalog_conditions is None
        else catalog_conditions
    )
    return [
        _evidence(_model_evidence(item), entry)
        for item, entry in zip(datasets, conditions, strict=True)
    ]


class _Evidence(NamedTuple):
    """What one input dataset's metadata supports."""

    text: str
    title: str
    original_title: str
    columns: tuple[str, ...]
    record_totals: frozenset[str]
    numbers: set
    formats: set
    declared_span: _DateSpan | None
    stated_ranges: set[_DateSpan]
    date_points: frozenset[tuple[int, ...]]
    file_years: frozenset[int]
    filename_only_years: frozenset[int]
    non_file_numbers: set[float]
    folded: str
    words: frozenset


def _values(item, *, excluded=("number",)):
    """String forms of the selected model input values."""
    if type(item) is dict:
        return [
            text
            for key, value in item.items()
            if key not in excluded
            for text in _values(value, excluded=excluded)
        ]
    if type(item) in (list, tuple):
        return [
            text
            for value in item
            for text in _values(value, excluded=excluded)
        ]
    return [] if item is None else [str(item)]


def _metadata_segments(values):
    return (
        segment
        for value in values
        for segment in _SEGMENT.split(value)
        if not _ADDRESSED.search(segment)
    )


def _non_file_numbers(item, normalized):
    # Resource names can repeat the same filenames that supply file_years.
    values = _values(item, excluded=("number", "file_years", "name"))
    return _numbers(
        " ".join(
            clause[0]
            for segment in _metadata_segments(
                map(normalized.__getitem__, values)
            )
            for clause in _CLAUSE.finditer(segment)
            if not _FILE_WORD.search(clause[0])
        )
    )


def _year_span(coverage):
    start, end = coverage["start"], coverage["end"]
    # A single recorded endpoint supports its own year.
    span = _date_span(start or end, end or start)
    return (span[0][0], span[1][0]) if span is not None else None


def _filename_only_years(item, conditions):
    if conditions is None:
        years = item.get("file_years", ())
        title_period = None
    else:
        years = conditions["file_years"]
        title_period = conditions.get("title_coverage")
    if not years:
        return frozenset()
    # Reuse the catalog's four-digit year rule on the sealed title. The
    # latest projected file year suffices because only those years matter.
    title_years = file_years([item.get("title", "")], str(max(years)))
    spans = [
        span
        for period in (item["coverage"], title_period)
        if period is not None and (span := _year_span(period)) is not None
    ]
    return frozenset(
        year
        for year in years
        if year not in title_years
        and not any(first <= year <= last for first, last in spans)
    )


def _stated_ranges(segments):
    return {
        span
        for segment in segments
        for _match, span in _date_ranges(segment)
        if span is not None
    }


def _record_totals(description, resources, normalized):
    count_texts = (
        description,
        *(
            normalized.get(resource.get("excerpt", ""), "")
            for resource in resources
        ),
    )
    return frozenset(
        _record_value(match)
        for segment in _metadata_segments(count_texts)
        for match in _RECORD_TOTAL.finditer(segment)
    )


def _offered_formats(formats, normalized):
    return {
        name for label in formats if (name := _label_format(normalized[label]))
    }


def _content_words(folded):
    return frozenset(
        _stem(word) for kind, word in _letter_units(folded) if kind == "word"
    )


def _evidence(item, conditions=None) -> _Evidence:
    """Index one input dataset's metadata, without text addressed to a
    reader or a model."""
    values = _values(item)
    normalized = {value: _normalized(value) for value in dict.fromkeys(values)}
    title, description = (
        normalized.get(item.get(field, ""), "")
        for field in ("title", "description")
    )
    resources = item.get("resources", ())
    text = " ".join(_metadata_segments(map(normalized.__getitem__, values)))
    folded = _fold(text)
    time_segments = tuple(_metadata_segments((title, description)))
    stated_ranges = _stated_ranges(time_segments)
    years = frozenset(item.get("file_years", ()))
    return _Evidence(
        text=text,
        title=title.strip().lower(),
        original_title=item.get("title", "").strip(),
        columns=tuple(
            normalized[column].strip().lower()
            for resource in resources
            for column in resource.get("columns", ())
        ),
        record_totals=_record_totals(description, resources, normalized),
        # The model reads each dataset's position number in its input, so
        # that number stays evidence for numbers, though not for words.
        numbers=_numbers(text) | _numbers(str(item.get("number", ""))),
        formats=_offered_formats(item["formats"], normalized),
        declared_span=_date_span(
            item["coverage"]["start"], item["coverage"]["end"]
        ),
        stated_ranges=stated_ranges,
        date_points=_calendar_points(
            item["coverage"], stated_ranges, time_segments, years
        ),
        file_years=years,
        filename_only_years=_filename_only_years(item, conditions),
        non_file_numbers=_non_file_numbers(item, normalized),
        folded=folded,
        words=_content_words(folded),
    )
