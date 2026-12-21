"""Read combinations that cannot be represented as independent filters."""

import re
from dataclasses import dataclass, field

from search.planning.predicates import date_bounds

from ..shared.dates import Interval
from . import extract
from .calendar_masking import without_titles
from .calendar_ranges import range_text
from .check.file_polarity import file_polarities
from .civil_dates import stated_civil_periods
from .commit import with_confirmed_time
from .condition_edits import ConditionChoice, choose_formats
from .file_edits import MAX_FORMAT_VALUES
from .file_grounding import (
    _civil_bounds,
    cross_field_alternatives,
    paired_conditions,
    split_clauses,
    stated_formats,
)
from .notice_codes import coded
from .public_replies import MESSAGES
from .wire_types import SearchState

_EXCLUDED_YEAR = re.compile(
    r"\s*[,，]?\s*(?:但是?\s*)?(?:不要|排除|不含|\bexcluding|\bexcept)"
    r"\s*(?<!\d)([12]\d{3})(?!\d)(?:\s*年)?(?=\s*(?:的|[,，。]|$))",
    re.IGNORECASE,
)
UPDATE_DATE = re.compile(
    r"最後更新|更新日[期]?|\blast\s+(?:update[ds]?|modified)\b", re.I
)


def _range_with_year_exclusion(query):
    """Keep a stated civil interval when the user asks to leave a year out."""
    text = without_titles(query).rstrip(" .!?。")
    excluded = _EXCLUDED_YEAR.search(text)
    if not excluded:
        return None
    periods = stated_civil_periods(text[: excluded.start()])
    if len(periods) != 1:
        return None
    ((start, end),) = periods
    low, high = date_bounds(excluded.group(1))[:2]
    if start <= low <= high <= end and (start, end) != (low, high):
        return _civil_bounds(start, end), excluded.group(1)
    return None


@dataclass(frozen=True)
class ConditionLimits:
    time: Interval | None = None
    formats: list[str] = field(default_factory=list)
    choices: list[ConditionChoice] = field(default_factory=list)
    warning: str = ""
    withdrawals: frozenset[str] = frozenset()

    @property
    def active(self):
        return bool(self.warning)

    def apply(self, plan, state, withdrawn=frozenset()):
        if self.time:
            plan = with_confirmed_time(plan, (self.time.start, self.time.end))
        if self.formats:
            previous = state if plan.action == "refine" else SearchState()
            held = [
                name
                for name in getattr(previous.formats, "include", ())
                if name in self.withdrawals - withdrawn
            ]
            formats = list(dict.fromkeys(held + self.formats))[
                :MAX_FORMAT_VALUES
            ]
            edit = choose_formats(previous, formats)
            if isinstance(edit.exclude, list):
                edit = edit.model_copy(
                    update={
                        "exclude": [
                            name
                            for name in edit.exclude
                            if name not in withdrawn
                        ]
                        or "clear",
                    }
                )
            plan = plan.model_copy(update={"formats": edit})
        return plan


def condition_limits(query, previous=None):
    limits = _literal_condition_limits(query, previous)
    if (
        limits.active
        and extract.calendar_for_search(query).reason == "reversed_time"
    ):
        return ConditionLimits()
    return limits


def _literal_condition_limits(query, previous):
    text = without_titles(query)
    if UPDATE_DATE.search(text):
        return ConditionLimits()
    saved = set(previous.include + previous.exclude) if previous else set()
    withdrawn = saved & file_polarities(text, "formats")[1] if saved else set()
    choices = paired_conditions(_without_withdrawal_clauses(text, withdrawn))
    if choices:
        start = min(date_bounds(choice.time.start)[0] for choice in choices)
        end = max(date_bounds(choice.time.end)[1] for choice in choices)
        choices = [
            choice for choice in choices if choice.format not in withdrawn
        ]
        if choices:
            return ConditionLimits(
                time=_civil_bounds(start, end),
                formats=list(dict.fromkeys(c.format for c in choices))
                if len(choices) > 1
                else [],
                choices=choices,
                warning=MESSAGES["paired_conditions"],
                withdrawals=frozenset(withdrawn),
            )
    if excluded := _range_with_year_exclusion(query):
        bounds, year = excluded
        return ConditionLimits(
            time=bounds,
            warning=coded(
                "condition_warning",
                MESSAGES["year_exclusion"].format(year=year),
                kind="exclude_year",
                year=int(year),
            ),
        )
    if cross_field_alternatives(text):
        return _partial_condition_limits(text)
    return ConditionLimits()


def _without_withdrawal_clauses(text, withdrawn):
    if not withdrawn:
        return text
    return "".join(
        clause
        for clause in split_clauses(text)
        if not (
            (names := stated_formats(clause))
            and names <= withdrawn
            and not stated_civil_periods(clause)
            and names <= file_polarities(clause, "formats")[1]
        )
    )


def _partial_condition_limits(text):
    """Use the bounded civil envelope even if branches cannot be offered."""
    periods = stated_civil_periods(text)
    time = None
    if periods and all(low <= high for low, high in periods):
        time = _civil_bounds(
            min(low for low, _ in periods), max(high for _, high in periods)
        )
    return ConditionLimits(
        time=time,
        warning=coded(
            "condition_warning",
            MESSAGES["paired_conditions"]
            + "這次先用能套用的條件搜尋，可將原本的條件分開查詢。",
            kind="partial",
        ),
    )


def condition_warning(limits):
    if not limits.formats or limits.time is None:
        return limits.warning or None
    time = limits.time
    period = range_text(time.start, time.end)
    formats = " 或 ".join(limits.formats)
    alternatives = _extra_pairings(limits.choices)
    extra = (
        " 或".join(
            f" {range_text(date, date)}的 {format}"
            for date, format in alternatives
        )
        or "其他年份與格式的組合"
    )
    return coded(
        "condition_warning",
        f"{limits.warning}這次先用 {period}、{formats} 搜尋，"
        f"結果可能包含{extra}。",
        kind="paired",
        period={"start": time.start, "end": time.end},
        formats=limits.formats,
        alternatives=[
            {"date": date, "format": format} for date, format in alternatives
        ],
    )


def _extra_pairings(choices):
    if len(choices) == 2:
        first, second = choices
        if first.time.start == first.time.end and (
            second.time.start == second.time.end
        ):
            return [
                (first.time.start, second.format),
                (second.time.start, first.format),
            ]
    return []
