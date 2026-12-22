# Dates, eras, and clarification

[Calendar parsing](../search/api/conversation/calendar.py) validates dates and
[era conversion](../search/api/conversation/calendar_eras.py) normalizes them
to Gregorian dates. The conversation engine coordinates condition planning.
See the [search guide](guide/using-search.md), [relative date rules](SEARCH_RELATIVE_TIME.md),
and [lunar text search](SEARCH_LUNAR_TEXT_SEARCH.md).

## Era rules

| Input | Behavior |
|---|---|
| `111 年的澎湖古蹟資料` (Penghu historic sites in year 111) | Ask whether the year is ROC or CE. |
| `民國 111 年` or `民國一百一十一年` (ROC year 111, in digits or Chinese numerals) | Add 1911 to get 2022 and include a conversion notice. |
| `西元 111 年` (111 CE) | Keep the year as 0111 CE. |
| `民國 113 年 2 月 29 日` (February 29, ROC year 113) | Validate the leap day and convert it to 2024-02-29. |
| `民國 111 年 2 月 29 日` (February 29, ROC year 111) | Ask for clarification because the date is invalid. Keep the previous conditions. |
| `最近三年` (the past three years) | Apply the relative time rules. |

ROC and CE are year-numbering systems. Lunar and Gregorian are calendars.
An explicit ROC date uses the Gregorian month and day unless the user marks
it as lunar. Lunar conversion is outside the scope of this parser.

## Preserve meaning and state

The code can supply an interval for a single unambiguous date with no range
or exclusion language. It leaves multiple dates, before or after constraints,
quarters, half-years, and requests to remove restrictions to the planner so
the full request retains its meaning.

Scope and input validation use the original query. Clarification leaves
committed state intact. When a user supplies an explicit era or Gregorian
date, the engine replaces only the corrected pending date in the planner's
copy of the input. The topic, formats, and other conditions stay in place.
If a complex range cannot be recognized, the engine leaves it intact and can
ask the user to restate the full request.

Format edits distinguish `keep`, `clear`, and replacement with 1–4 allowlisted
values separately for `include` and `exclude`. An empty array cannot represent
both keeping and clearing a group. Without a committed topic, the model
cannot directly refine the empty state.

Date filters compare the period the data covers. The metadata modification
date plays no role. Records with unknown dates stay marked, and a valid query
date yields no coverage guarantee for individual cards. The service has
no general parser for academic years, fiscal years, historical eras, or
arbitrary calendars.

When changing these rules, check `tests/api/conversation/test_conversation*.py` and run
`bash scripts/test-search-web.sh` to cover era clarification, leap days, format retention,
and date replacement across turns. Evaluate real model quality separately
with a fixed set of queries.
